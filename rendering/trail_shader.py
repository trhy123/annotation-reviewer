"""Frame-independent trail geometry shared by preview, tracking and export."""
from dataclasses import dataclass

import numpy as np
from rendering.trail_styles import segment_offsets, trail_fade_distance


@dataclass(frozen=True)
class TrailShaderBatch:
    key: tuple
    vertices: np.ndarray  # x1,y1,x2,y2,frame1,frame2,distance offset
    spec: object
    color: object
    first_frame: int
    last_frame: int
    mode: str = 'before'
    group_key: tuple | None = None  # Entity/mode identity, shared by incremental blocks.

    def visible(self, frame):
        if not len(self.vertices):
            return False
        if self.spec.simple:
            return True
        first,last=float(self.vertices[0,4]),float(self.vertices[-1,5])
        limit=self.spec.frame_limit
        if self.mode=='before':
            return first <= frame and (limit is None or last >= frame-max(1,limit))
        return last >= frame and (limit is None or first <= frame+max(1,limit))

    def uniforms(self, frame):
        from rendering.trail_overlay_store import _style_code
        spec = self.spec
        style = int(_style_code(spec.line_style))
        distance = trail_fade_distance(frame, self.mode, (self.first_frame, self.last_frame),
                                       spec.frame_limit, spec.far_at)
        return dict(u_near=(*self.color.near_rgb, spec.near_alpha),
            u_far=(*self.color.far_rgb, spec.far_alpha),
            u_time=(frame, frame-distance, frame+distance, spec.frame_limit or -1),
            u_trail=(spec.near_width, spec.far_width, style, float(spec.simple)),
            u_after=float(self.mode == 'after'))

    def cpu_instances(self, frame):
        """Exact fallback for a shader compilation/availability failure."""
        data = self.vertices
        spec = self.spec
        if not len(data):
            return np.empty((0, 12), np.float32)
        if self.mode == 'before':
            age = frame-np.maximum(data[:, 4], data[:, 5])
        else:
            age = np.minimum(data[:, 4], data[:, 5])-frame
        denominator = trail_fade_distance(frame, self.mode, (self.first_frame, self.last_frame),
                                          spec.frame_limit, spec.far_at)
        mask = np.ones(len(data), bool) if spec.simple else (age >= 0)
        if not spec.simple and spec.frame_limit:
            mask &= age <= spec.frame_limit
        ratio = np.zeros(len(data)) if spec.simple else np.clip(age/denominator, 0, 1)
        width = spec.near_width+(spec.far_width-spec.near_width)*ratio
        mask &= width > 0
        values = self.uniforms(frame)
        near, far = np.array(values['u_near']), np.array(values['u_far'])
        result = np.zeros((np.count_nonzero(mask), 12), np.float32)
        result[:, :4] = data[mask, :4]
        result[:, 4:8] = np.clip(np.rint(near+(far-near)*ratio[mask, None]), 0, 255)/255
        result[:, 8] = width[mask]
        result[:, 9] = values['u_trail'][2]
        result[:, 11] = data[mask, 6]
        return result


class PendingTrailGeometry:
    """Only rebuild 256-frame blocks touched by a point or its spline neighbors."""
    def __init__(self):
        self.token = None
        self.version = -1
        self.points = {}
        self.blocks = {}
        self.serial = 0

    def batches(self, buffer, spec, color, bounds=None, *, camera_motion=None):
        from tracking.trajectory_edit import smooth_segments
        camera_key = camera_motion.key if camera_motion is not None else None
        fresh = self.token != buffer.token or self.version > buffer.version or getattr(self, 'camera_key', None) != camera_key
        self.camera_key = camera_key
        changes = getattr(buffer, 'changes', ())
        if not fresh and buffer.version != self.version and (not changes or changes[0][0] > self.version+1):
            fresh = True
        if fresh:
            self.token = buffer.token
            self.points = {f:(float(r['x']),float(r['y'])) for f,r in buffer.merged_rows().items()}
            self.blocks.clear()
            dirty = {f//256 for f in self.points}
        else:
            changed = [f for version,f in changes if version > self.version]
            dirty = {neighbor//256 for f in changed for neighbor in range(max(1,f-2), f+3)}
            for f in changed:
                row = buffer.rows.get(f) or (buffer.original[f][0] if f in buffer.original else None)
                if row is None or f in buffer.deleted:
                    self.points.pop(f, None)
                else:
                    self.points[f] = (float(row['x']), float(row['y']))
        if getattr(self, 'simple', None) != spec.simple:
            dirty.update(f//256 for f in self.points)
        self.simple = spec.simple
        for block in dirty:
            a,b = block*256,(block+1)*256
            points = np.array([(f,*self.points[f]) for f in range(max(1,a-1),b+3) if f in self.points],float).reshape(-1,3)
            if camera_motion is not None and len(points):
                points = np.asarray(camera_motion.reference_points(points), dtype=float).reshape(-1, 3)
            if spec.simple:
                segments = np.column_stack((points[:-1],points[1:]))
                segments = segments[np.diff(points[:,0]) == 1]
            else:
                segments = smooth_segments(points)
            segments = segments[(segments[:,0] >= a)&(segments[:,0] < b)]
            if len(segments):
                self.serial += 1
                vertices = np.ascontiguousarray(segments[:,[1,2,4,5,0,3]],np.float64)
                vertices = np.column_stack((vertices,segment_offsets(vertices[:,:4])))
                self.blocks[block] = ((self.token,block,self.serial),vertices)
            else:
                self.blocks.pop(block,None)
        self.version = buffer.version
        ranges = buffer.visible_intervals.ranges
        first,last = bounds or ((ranges[0][0],ranges[-1][1]) if ranges else (0,0))
        result = []
        previous = None
        carry = 0.
        phase_cache = getattr(self, '_phase_cache', {})
        next_cache = {}
        patterned = str(spec.line_style).lower() not in ('solid', '')
        for block, (key, vertices) in sorted(self.blocks.items()):
            values = vertices
            phase = 0.
            if patterned and previous is not None and len(values):
                if (abs(previous[5] - values[0, 4]) < 1e-5
                        and np.allclose(previous[2:4], values[0, :2], rtol=0, atol=1e-5)):
                    phase = carry
            adjusted_key = (key, phase, tuple(spec.frame_ranges))
            cached = phase_cache.get(block)
            if cached is not None and cached[0] == adjusted_key:
                adjusted = cached[1]
            else:
                adjusted = values.copy()
                if phase and len(adjusted):
                    breaks = np.flatnonzero(np.any(adjusted[1:, :2] != adjusted[:-1, 2:4], axis=1)
                                             | (adjusted[1:, 4] != adjusted[:-1, 5])) + 1
                    end = int(breaks[0]) if len(breaks) else len(adjusted)
                    adjusted[:end, 6] += phase
                if spec.frame_ranges:
                    keep = np.zeros(len(adjusted), bool)
                    for a, b in spec.frame_ranges:
                        keep |= (adjusted[:, 4:6].min(axis=1) >= min(a, b)) & (adjusted[:, 4:6].max(axis=1) <= max(a, b))
                    adjusted = adjusted[keep]
            next_cache[block] = (adjusted_key, adjusted)
            # Carry the unfiltered path phase: changing visible frame ranges
            # must not slide the dash pattern along an otherwise static path.
            if len(values):
                previous = values[-1]
                disconnected = (np.any(values[1:, :2] != values[:-1, 2:4], axis=1)
                                | (values[1:, 4] != values[:-1, 5]))
                last_phase = phase if not np.any(disconnected) else 0.
                carry = float(values[-1, 6] + np.linalg.norm(values[-1, 2:4] - values[-1, :2]) + last_phase)
            if len(adjusted):
                result.append(TrailShaderBatch(adjusted_key, adjusted, spec, color, first, last,
                    group_key=(buffer.token, 'before')))
        self._phase_cache = next_cache
        return tuple(result)
