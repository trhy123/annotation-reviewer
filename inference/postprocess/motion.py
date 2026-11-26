"""Detection postprocessing: motion; uses the analyzer's shared per-video state."""
import numpy as np
import cv2
import os


class MotionMixin:
    def _update_recent_bee_history(self, frame_id, detections):
        if not self.modules['species_rules']:
            return
        centers = []
        for det in detections:
            if int(det.get("cls", -1)) != int(self.bee_class_id):
                continue
            x, y, w, h = [float(v) for v in det["box"]]
            centers.append((x, y, max(1.0, min(w, h))))
        self.recent_bee_centers.append((int(frame_id), centers))
        keep = max(1, int(self.parameters["DROP_OCCUPANCY_LOOKBACK_FRAMES"]))
        if len(self.recent_bee_centers) > keep:
            self.recent_bee_centers = self.recent_bee_centers[-keep:]


    def _estimate_camera_motion(self, frame):
        cache = getattr(self, '_frame_features', None)
        if cache is not None:
            return cache.motion(self._processing_frame, frame)
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        h, w = gray.shape[:2]
        max_dim = max(int(os.environ.get("INFERENCE_MOTION_MAX_DIM", os.environ.get("DETECTION_MOTION_MAX_DIM", "480")) or 480), 120)
        scale = min(1.0, float(max_dim) / float(max(1, max(w, h))))
        if scale < 1.0:
            gray_small = cv2.resize(gray, (max(1, int(round(w * scale))), max(1, int(round(h * scale)))), interpolation=cv2.INTER_AREA)
        else:
            gray_small = gray
        blur = cv2.GaussianBlur(gray_small, (5, 5), 0)
        if self.prev_gray_for_cam is None:
            self.prev_gray_for_cam = blur
            return {"valid": False, "dx": 0.0, "dy": 0.0, "mag": 0.0}
        try:
            shift_xy, _ = cv2.phaseCorrelate(np.float32(self.prev_gray_for_cam), np.float32(blur))
            inv_scale = 1.0 / max(1e-6, float(scale))
            dx = float(shift_xy[0]) * inv_scale
            dy = float(shift_xy[1]) * inv_scale
            motion = {"valid": True, "dx": dx, "dy": dy, "mag": float(np.hypot(dx, dy))}
        except Exception:
            motion = {"valid": False, "dx": 0.0, "dy": 0.0, "mag": 0.0}
        self.prev_gray_for_cam = blur
        return motion


    def _detect_camera_motion_from_bees(self, detections, phase_motion):
        if not self.modules['species_rules']:
            self.current_camera_motion = {'active': False, 'dx': 0.0, 'dy': 0.0, 'support': 0}
            return dict(self.current_camera_motion)
        bee_points = []
        for det in detections:
            if int(det.get("cls", -1)) != int(self.bee_class_id):
                continue
            x, y = [float(v) for v in det["box"][:2]]
            bee_points.append((x, y))

        result = {"active": False, "dx": 0.0, "dy": 0.0, "support": 0}
        prev_points = list(self.prev_frame_bee_centers)
        self.prev_frame_bee_centers = list(bee_points)
        if (
            len(prev_points) < int(self.parameters["CAMERA_MOTION_MIN_SUPPORT"])
            or len(bee_points) < int(self.parameters["CAMERA_MOTION_MIN_SUPPORT"])
            or not bool(phase_motion.get("valid", False))
        ):
            self.current_camera_motion = dict(result)
            return result

        phase_dx = float(phase_motion.get("dx", 0.0))
        phase_dy = float(phase_motion.get("dy", 0.0))
        phase_mag = float(phase_motion.get("mag", 0.0))
        if phase_mag < float(self.parameters["CAMERA_MOTION_MIN_MAG_PX"]):
            self.current_camera_motion = dict(result)
            return result

        match_gate = max(
            6.0,
            float(self.parameters["CAMERA_MOTION_MATCH_DIST_FACTOR"]) * max(1.0, float(self.current_median_bee_w)) + 0.5 * phase_mag,
        )
        used_curr = set()
        displacements = []
        for px, py in prev_points:
            best_idx = None
            best_dist = None
            target_x = float(px + phase_dx)
            target_y = float(py + phase_dy)
            for idx, (cx, cy) in enumerate(bee_points):
                if idx in used_curr:
                    continue
                dist = float(np.hypot(cx - target_x, cy - target_y))
                if dist > match_gate:
                    continue
                if best_dist is None or dist < best_dist:
                    best_dist = dist
                    best_idx = idx
            if best_idx is None:
                continue
            used_curr.add(best_idx)
            cx, cy = bee_points[best_idx]
            displacements.append((float(cx - px), float(cy - py)))

        if len(displacements) < int(self.parameters["CAMERA_MOTION_MIN_SUPPORT"]):
            self.current_camera_motion = dict(result)
            return result

        dx_vals = np.array([d[0] for d in displacements], dtype=np.float32)
        dy_vals = np.array([d[1] for d in displacements], dtype=np.float32)
        med_dx = float(np.median(dx_vals))
        med_dy = float(np.median(dy_vals))
        residual_gate = max(3.0, float(self.parameters["CAMERA_MOTION_RESIDUAL_FACTOR"]) * max(1.0, float(self.current_median_bee_w)))
        support = 0
        for dx, dy in displacements:
            if float(np.hypot(dx - med_dx, dy - med_dy)) <= residual_gate:
                support += 1
        if support < max(int(self.parameters["CAMERA_MOTION_MIN_SUPPORT"]), int(np.ceil(float(self.parameters["CAMERA_MOTION_SUPPORT_RATIO"]) * len(displacements)))):
            self.current_camera_motion = dict(result)
            return result

        med_mag = float(np.hypot(med_dx, med_dy))
        if med_mag < float(self.parameters["CAMERA_MOTION_MIN_MAG_PX"]):
            self.current_camera_motion = dict(result)
            return result

        align_cos = ((med_dx * phase_dx) + (med_dy * phase_dy)) / max(1e-6, med_mag * phase_mag)
        if align_cos < float(self.parameters["CAMERA_MOTION_PHASE_ALIGN_COS"]):
            self.current_camera_motion = dict(result)
            return result

        if abs(med_mag - phase_mag) > max(3.0, 0.75 * phase_mag):
            self.current_camera_motion = dict(result)
            return result

        result = {
            "active": True,
            "dx": -med_dx,
            "dy": -med_dy,
            "support": int(support),
        }
        self.current_camera_motion = dict(result)
        return result


    def _recent_bee_presence_count(self, x, y, ref_size):
        r = max(6.0, float(ref_size) * float(self.parameters["DROP_OCCUPANCY_RADIUS_FACTOR"]))
        rr = r * r
        cnt = 0
        for _, centers in self.recent_bee_centers:
            for cx, cy, _ in centers:
                dx = float(x) - float(cx)
                dy = float(y) - float(cy)
                if dx * dx + dy * dy <= rr:
                    cnt += 1
        return cnt


    def _is_recent_region_sparse(self, x, y, ref_size):
        return self._recent_bee_presence_count(x, y, ref_size) <= 1


    def _stage_camera_motion(self, ctx):
        ctx.phase_motion = self._estimate_camera_motion(ctx.frame)
        ctx.camera_shift = float(ctx.phase_motion.get("mag", 0.0))
        ctx.frame_camera_motion = self._detect_camera_motion_from_bees(ctx.detections, ctx.phase_motion)
        ctx.profile_mark("motion_done", ctx.frame_id)


