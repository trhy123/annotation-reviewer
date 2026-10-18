"""Time-preserving trajectory geometry; no GUI or session mutations."""
import numpy as np


def _arc(points):
    return np.r_[0., np.cumsum(np.linalg.norm(np.diff(points, axis=0), axis=1))]


def _sample_path(points, progress):
    distance = _arc(points)
    keep = np.r_[True, np.diff(distance) > 1e-12]
    return np.column_stack([np.interp(progress, distance[keep], points[keep, axis]) for axis in range(2)])


def redistribute_positions(frames, xy, preset='Uniform speed', influence=1.,
                          acceleration=0., turns=.5, transition=.5, endpoints='Keep', locked=()):
    """Change arc progress only. Preserve frame membership, gaps and locked points.

    These are motion assumptions, not recovered observations. The time base is
    actual picture ordinal, deliberately independent of container PTS gaps.
    """
    xy, frames = np.asarray(xy, float), np.asarray(frames, int)
    result = xy.copy()
    influence = float(np.clip(influence, 0, 1))
    if len(xy) < 3 or influence == 0:
        return result
    valid = ('Uniform speed', 'Constant acceleration', 'Ease in/out', 'Curvature-aware')
    if preset not in valid:
        raise ValueError('Unknown redistribution preset')
    protected = {0, len(xy)-1} | set(locked)
    for i in np.flatnonzero(np.diff(frames) != 1):
        protected.update((int(i), int(i+1)))
    for first, last in zip(sorted(protected)[:-1], sorted(protected)[1:]):
        if last-first < 2:
            continue
        part = xy[first:last+1]
        original = _arc(part)
        length = original[-1]
        if length < 1e-9:
            continue
        u = (frames[first:last+1]-frames[first])/(frames[last]-frames[first])
        if preset == 'Uniform speed':
            target = u*length
        elif preset == 'Constant acceleration':
            bias = float(np.clip(acceleration, -1, 1))
            target = length*((1-bias)*u+bias*u*u)
        elif preset == 'Ease in/out':
            grid = np.linspace(0., 1., 1025)
            ramp = .05+.45*float(np.clip(transition, 0, 1))
            a = b = 0.
            if endpoints == 'Keep':
                a = min(2., original[1]/length/max(u[1], 1e-9))
                b = min(2., (length-original[-2])/length/max(1-u[-2], 1e-9))
            peak = max(0., (1-.5*ramp*(a+b))/(1-ramp))
            smooth = lambda v: v*v*(3-2*v)
            velocity = np.full(len(grid), peak)
            left, right = grid < ramp, grid > 1-ramp
            velocity[left] = a+(peak-a)*smooth(grid[left]/ramp)
            velocity[right] = b+(peak-b)*smooth((1-grid[right])/ramp)
            progress = np.r_[0., np.cumsum((velocity[:-1]+velocity[1:])*.5)]
            target = np.interp(u, grid, progress/progress[-1])*length
        else:
            distance = np.linspace(0., length, min(2049, max(65, len(part)*3)))
            curve = _sample_path(part, distance)
            tangent = np.gradient(curve, distance, axis=0)
            tangent /= np.maximum(np.linalg.norm(tangent, axis=1)[:, None], 1e-9)
            curvature = np.linalg.norm(np.gradient(tangent, distance, axis=0), axis=1)
            curvature = np.convolve(np.pad(curvature, (3, 3), mode='edge'), np.ones(7)/7, mode='valid')
            velocity = 1/np.sqrt(1+20*float(np.clip(turns, 0, 1))*length*curvature)
            if endpoints == 'Stop':
                velocity[[0, -1]] = 0.
            acceleration_limit = 1/(length*(.01+float(np.clip(transition, 0, 1))))
            for i in range(1, len(velocity)):
                velocity[i] = min(velocity[i], np.sqrt(velocity[i-1]**2+2*acceleration_limit*(distance[i]-distance[i-1])))
            for i in range(len(velocity)-2, -1, -1):
                velocity[i] = min(velocity[i], np.sqrt(velocity[i+1]**2+2*acceleration_limit*(distance[i+1]-distance[i])))
            duration = np.r_[0., np.cumsum(2*np.diff(distance)/np.maximum(velocity[:-1]+velocity[1:], 1e-9))]
            target = np.interp(u, duration/duration[-1], distance)
        progress = (1-influence)*original+influence*target
        result[first:last+1] = _sample_path(part, progress)
        result[[first, last]] = xy[[first, last]]
    return result


def redraw_positions(frames, xy, stroke, lock_endpoints=True, locked=()):
    """One stroke changes geometry; mouse speed never becomes measured speed."""
    xy, stroke = np.asarray(xy, float), np.asarray(stroke, float)
    if len(stroke) < 2 or len(xy) < 2:
        return xy.copy()
    stroke = stroke[np.r_[True, np.linalg.norm(np.diff(stroke, axis=0), axis=1) > 1e-6]]
    if len(stroke) < 2:
        return xy.copy()
    if np.linalg.norm(stroke[0]-xy[-1])+np.linalg.norm(stroke[-1]-xy[0]) < np.linalg.norm(stroke[0]-xy[0])+np.linalg.norm(stroke[-1]-xy[-1]):
        stroke = stroke[::-1].copy()
    if lock_endpoints:
        stroke = np.vstack([xy[0], stroke, xy[-1]])
    length = _arc(stroke)[-1]
    progress = _arc(xy)
    if progress[-1] < 1e-9:
        progress = np.linspace(0., 1., len(xy))
    else:
        progress /= progress[-1]
    result = _sample_path(stroke, progress*length)
    for i in locked:
        result[i] = xy[i]
    if lock_endpoints:
        result[[0, -1]] = xy[[0, -1]]
    return result


def smooth_segments(points):
    """Vectorized equivalent of the display's three samples per contiguous frame."""
    p = np.asarray(points, dtype=float).reshape(-1, 3)
    if len(p) < 2:
        return np.empty((0, 6), dtype=float)
    cuts = np.flatnonzero(np.diff(p[:, 0]) != 1) + 1
    output = []
    for group in np.split(p, cuts):
        if len(group) < 2:
            continue
        if len(group) == 2:
            output.append(np.concatenate([group[:1], group[1:]], axis=1))
            continue
        p0 = np.vstack([group[0], group[:-2]])
        p1, p2 = group[:-1], group[1:]
        p3 = np.vstack([group[2:], group[-1]])
        t = np.array([0., 1/3, 2/3])[None, :, None]
        xy = .5*(2*p1[:, None, 1:] + (-p0+p2)[:, None, 1:]*t
                 + (2*p0-5*p1+4*p2-p3)[:, None, 1:]*t*t
                 + (-p0+3*p1-3*p2+p3)[:, None, 1:]*t*t*t)
        frames = p1[:, None, :1] + (p2-p1)[:, None, :1]*t
        samples = np.vstack([np.concatenate([frames, xy], axis=2).reshape(-1, 3), group[-1]])
        output.append(np.concatenate([samples[:-1], samples[1:]], axis=1))
    return np.concatenate(output) if output else np.empty((0, 6))


def nearest_frame(points, query, transform, current_frame, radius=12, *, segments=None):
    """Hit a displayed spline in screen pixels; choose nearest time at crossings."""
    if segments is None:
        segments = smooth_segments(points)
    if not len(segments):
        p = np.asarray(points, dtype=float).reshape(-1, 3)
        if not len(p):
            return None
        segments = np.concatenate([p, p], axis=1)
    a = segments[:, 1:3] @ transform[:, :2].T + transform[:, 2]
    b = segments[:, 4:6] @ transform[:, :2].T + transform[:, 2]
    delta = b-a
    t = np.clip(np.sum((np.asarray(query)-a)*delta, axis=1)/np.maximum(np.sum(delta*delta, axis=1), 1e-12), 0, 1)
    distance = np.linalg.norm(a+t[:, None]*delta-np.asarray(query), axis=1)
    best = float(distance.min())
    if best > radius:
        return None
    times = segments[:, 0] + t*(segments[:, 3]-segments[:, 0])
    candidates = np.flatnonzero(distance <= best+.25)
    chosen = candidates[np.argmin(np.abs(times[candidates]-current_frame))]
    existing = np.asarray(points)[:, 0]
    return int(existing[np.argmin(np.abs(existing-times[chosen]))])



def simplify_indices(points, tolerance):
    """Ordered Douglas-Peucker controls; indices retain frame identity."""
    xy = np.asarray(points, float)
    keep = {0, len(xy)-1}
    stack = [(0, len(xy)-1)]
    while stack:
        a, b = stack.pop()
        if b <= a+1:
            continue
        delta = xy[b]-xy[a]
        t = np.clip((xy[a+1:b]-xy[a]) @ delta / max(float(delta @ delta), 1e-12), 0, 1)
        distances = np.linalg.norm(xy[a+1:b]-xy[a]-t[:, None]*delta, axis=1)
        i = int(np.argmax(distances))
        if distances[i] > tolerance:
            k = a+1+i
            keep.add(k)
            stack.extend(((a, k), (k, b)))
    return sorted(keep)


def ordered_projection(points, curve, strength=.15):
    """Monotone dynamic-programming projection with a weak time prior."""
    points, curve = np.asarray(points, float), np.asarray(curve, float)
    n, m = len(points), len(curve)
    if n <= 2:
        return np.array([curve[0], curve[-1]])[:n]
    extent = max(1., float(np.linalg.norm(np.ptp(curve, axis=0))))
    time = np.linspace(0, 1, m)
    cost = np.full(m, np.inf)
    cost[0] = 0.
    parents = np.zeros((n, m), np.uint16)
    for i in range(1, n):
        prefix = np.minimum.accumulate(cost)
        previous = np.maximum.accumulate(np.where(cost <= prefix, np.arange(m), 0))
        parents[i] = previous
        expected = i/(n-1)
        cost = prefix + np.sum((curve-points[i])**2, axis=1) + (extent*strength*(time-expected))**2
    indices = np.zeros(n, int)
    indices[-1] = m-1
    for i in range(n-1, 0, -1):
        indices[i-1] = parents[i, indices[i]]
    return curve[indices]


def smooth_positions(frames, xy, method, window=7, order=2, strength=1., tolerance=1.,
                     max_deviation=10., preserve_corners=True, locked=()):
    """Compute off-thread. Never change frame membership or bridge gaps."""
    from scipy.ndimage import median_filter
    from scipy.signal import savgol_filter
    from scipy.interpolate import make_smoothing_spline
    frames, xy = np.asarray(frames, int), np.asarray(xy, float)
    result = xy.copy()
    locked = set(locked) | {0, len(xy)-1}
    cuts = np.flatnonzero(np.diff(frames) != 1)+1
    for indices in np.split(np.arange(len(xy)), cuts):
        if len(indices) < 3:
            continue
        original = xy[indices]
        protected = {0, len(indices)-1}
        protected.update(i for i, j in enumerate(indices) if int(j) in locked)
        if preserve_corners and len(indices) > 2:
            vectors = np.diff(original, axis=0)
            lengths = np.linalg.norm(vectors, axis=1)
            cosines = np.sum(vectors[:-1]*vectors[1:], axis=1)/np.maximum(lengths[:-1]*lengths[1:], 1e-12)
            protected.update((np.flatnonzero((cosines < .5) & (np.minimum(lengths[:-1], lengths[1:]) > tolerance))+1).tolist())
        limits = sorted(protected)
        for a, b in zip(limits[:-1], limits[1:]):
            part = original[a:b+1]
            size = min(int(window)|1, len(part) if len(part)%2 else len(part)-1)
            if method == 'Median':
                value = median_filter(part, size=(max(1, size), 1), mode='nearest')
            elif method == 'Savitzky-Golay':
                value = savgol_filter(part, size, min(int(order), size-1), axis=0) if size >= 3 else part.copy()
            elif method == 'Smoothing spline':
                value = make_smoothing_spline(np.arange(len(part), dtype=float), part, lam=max(0., strength))(np.arange(len(part))) if len(part) >= 5 else part.copy()
            elif method == 'Simplify controls':
                knots = simplify_indices(part, max(0., tolerance))
                dense = []
                for first, last in zip(knots[:-1], knots[1:]):
                    dense.extend(np.linspace(part[first], part[last], min(256, max(4, (last-first)*4)), endpoint=False))
                dense.append(part[-1])
                # Bound memory for long almost straight trajectories.
                dense = np.asarray(dense)
                if len(dense) > 512:
                    dense = dense[np.linspace(0, len(dense)-1, 512).astype(int)]
                value = ordered_projection(part, dense)
            else:
                raise ValueError("Unknown smoothing method.")
            delta = value-part
            length = np.linalg.norm(delta, axis=1)
            value = part + delta*np.minimum(1., max(0., max_deviation)/np.maximum(length, 1e-12))[:, None]
            value[[0, -1]] = part[[0, -1]]
            result[indices[a:b+1]] = value
    return result


def transform_positions(xy, offset=(0.,0.), center=(0.,0.), scale=1., rotation=0.):
    """Transform centers in source pixels; positive rotation is counterclockwise."""
    angle=np.deg2rad(rotation)
    matrix=np.array([[np.cos(angle),np.sin(angle)],[-np.sin(angle),np.cos(angle)]])*scale
    return (np.asarray(xy,float)-center)@matrix.T+center+offset


class CurvePreview:
    """Exact initial points, local editable intervals and a delta-only journal."""
    def __init__(self, rows, start, end, mode='Bezier', mapping='Keep timing', fill=False):
        self.mode, self.mapping = mode, mapping
        self.rows = {int(f): dict(r) for f, r in rows.items() if start <= f <= end}
        existing = sorted(self.rows)
        if len(existing) < 2:
            raise ValueError("Select a range containing at least two existing positions.")
        self.added = set()
        if fill:
            for first, last in zip(existing[:-1], existing[1:]):
                for f in range(first+1, last):
                    t = (f-first)/(last-first)
                    row = dict(self.rows[first])
                    row.update({k: (1-t)*self.rows[first][k]+t*self.rows[last][k] for k in ('x','y','w','h')})
                    row['frame'] = f
                    self.rows[f] = row
                    self.added.add(f)
        self.frames = sorted(self.rows)
        self.base = np.array([[self.rows[f]['x'], self.rows[f]['y']] for f in self.frames], float)
        self.original = self.base.copy()
        self.index = {f:i for i,f in enumerate(self.frames)}
        self.anchors = {}
        self.edited = set()
        self.selected = self.frames[0]
        self.undo_steps, self.redo_steps = [], []
        self.revision = 0
        self._gesture = None
        self._rebuild_anchors(1.)

    def _rebuild_anchors(self, tolerance):
        selected=self.selected
        self.anchors = {}
        groups = np.split(np.arange(len(self.frames)), np.flatnonzero(np.diff(self.frames) != 1)+1)
        for group in groups:
            for local in simplify_indices(self.base[group], tolerance):
                self._add(self.frames[int(group[local])], self.base[int(group[local])])
        self.edited = set()
        frames=sorted(self.anchors)
        for first,last in zip(frames[:-1],frames[1:]):
            if last-first==self.index[last]-self.index[first]:
                self._prepare_interval(first,last)
        self.edited.clear()  # Handles are usable immediately; original per-frame points stay exact.
        self.selected = min(self.anchors, key=lambda f: abs(f-selected))

    def _add(self, frame, point):
        i = self.index[frame]
        before, after = max(0, i-1), min(len(self.base)-1, i+1)
        tangent = (self.base[after]-self.base[before])/max(1, self.frames[after]-self.frames[before])
        self.anchors[frame] = dict(point=np.asarray(point, float).copy(),
            incoming=np.asarray(point, float)-tangent/3, outgoing=np.asarray(point, float)+tangent/3,
            kind='Corner', locked=False)
        self.selected = frame

    @staticmethod
    def _copy(anchor):
        return {k: v.copy() if isinstance(v, np.ndarray) else v for k,v in anchor.items()}

    def snapshot(self):
        return dict(base=self.base, anchors={f:self._copy(a) for f,a in self.anchors.items()},
                    edited=set(self.edited), selected=self.selected, mapping=self.mapping)

    def remapped(self, mapper):
        """Retain editable handles and the lightweight gesture journal."""
        import copy
        from media.video_timeline import resolve_picture_refs, UnresolvedPicture
        result = copy.deepcopy(self)
        rows = {f: resolve_picture_refs(r, mapper) for f, r in result.rows.items()}
        labels = {f: int(r['frame']) for f, r in rows.items()}
        frames = [labels[f] for f in self.frames]
        if any(b <= a for a, b in zip(frames, frames[1:])):
            raise UnresolvedPicture('Trajectory preview contains repeated pictures; finish or discard this preview before reconciling.')
        pairs = lambda values: {(labels[a], labels[b]) for a, b in values}
        def state(value):
            value['edited'] = pairs(value['edited'])
            value['selected'] = labels[value['selected']]
            if 'anchors' in value:
                value['anchors'] = {labels[f]: a for f, a in value['anchors'].items()}
            return value
        result.rows = {labels[f]: r for f, r in rows.items()}
        result.frames = frames
        result.index = {f: i for i, f in enumerate(frames)}
        result.anchors = {labels[f]: a for f, a in result.anchors.items()}
        result.edited = pairs(result.edited)
        result.added = {labels[f] for f in result.added}
        result.selected = labels[result.selected]
        for name in ('undo_steps', 'redo_steps'):
            setattr(result, name, [({labels[f]: a for f, a in changes.items()}, state(before), state(after))
                                  for changes, before, after in getattr(result, name)])
        if result._gesture is not None:
            result._gesture = state(result._gesture)
        result.revision += 1
        return result

    def begin_edit(self):
        if self._gesture is None:
            self._gesture = self.snapshot()

    def end_edit(self):
        if self._gesture is None:
            return
        before, self._gesture = self._gesture, None
        after = self.snapshot()
        changed = {}
        for f in before['anchors'].keys() | after['anchors'].keys():
            a, b = before['anchors'].get(f), after['anchors'].get(f)
            if a is None or b is None or any(not np.array_equal(a[k], b[k]) for k in a):
                changed[f] = (a, b)
        if changed or before['base'] is not after['base'] or before['edited'] != after['edited'] or before['mapping'] != after['mapping']:
            for state in (before, after):
                state.pop('anchors')
            self.undo_steps.append((changed, before, after))
            self.redo_steps.clear()
        self.revision += 1

    def undo(self, redo=False):
        source, target = (self.redo_steps,self.undo_steps) if redo else (self.undo_steps,self.redo_steps)
        if not source:
            return False
        step = source.pop()
        changes, before, after = step
        state = after if redo else before
        for f, pair in changes.items():
            anchor = pair[1 if redo else 0]
            if anchor is None:
                self.anchors.pop(f, None)
            else:
                self.anchors[f] = self._copy(anchor)
        self.base, self.edited = state['base'], set(state['edited'])
        self.selected, self.mapping = state['selected'], state['mapping']
        target.append(step)
        self.revision += 1
        return True

    def _prepare_interval(self, first, last):
        if (first,last) in self.edited:
            return
        a,b = self.anchors[first],self.anchors[last]
        i,j = self.index[first],self.index[last]
        # Fit two control handles to the existing interval before deforming it.
        t = np.linspace(0,1,j-i+1)[:,None]
        weights = np.column_stack((3*(1-t[:,0])**2*t[:,0],3*(1-t[:,0])*t[:,0]**2))
        residual = self.base[i:j+1]-(1-t)**3*a['point']-t**3*b['point']
        if j-i > 1:
            controls = np.linalg.lstsq(weights[1:-1], residual[1:-1], rcond=None)[0]
            a['outgoing'],b['incoming'] = controls
        else:
            a['outgoing']=a['point']+(b['point']-a['point'])/3
            b['incoming']=b['point']-(b['point']-a['point'])/3
        self.edited.add((first,last))

    def add_anchor(self, frame):
        if frame not in self.index:
            raise ValueError("Choose an existing frame, or enable Fill gaps before starting.")
        if frame in self.anchors:
            self.selected=frame
            return
        own = self._gesture is None
        if own: self.begin_edit()
        xy = self.positions()[frame]
        frames = sorted(self.anchors)
        previous = max((f for f in frames if f < frame),default=frame)
        following = min((f for f in frames if f > frame),default=frame)
        if (previous,following) in self.edited:
            # Materialize only once before splitting, preserving every preview point.
            positions=self.positions()
            self.base=np.array([positions[f] for f in self.frames])
            self.edited.clear()
        self._add(frame,xy)
        for first,last in ((previous,frame),(frame,following)):
            if first!=last and last-first==self.index[last]-self.index[first]:
                self._prepare_interval(first,last)
                self.edited.discard((first,last))
        if own: self.end_edit()

    def remove_anchor(self, frame):
        frames=sorted(self.anchors)
        i=frames.index(frame)
        if i==0 or i==len(frames)-1 or self.anchors[frame]['locked']:
            raise ValueError("Endpoints and locked anchors cannot be removed.")
        self.begin_edit()
        first,last=frames[i-1],frames[i+1]
        self.anchors.pop(frame)
        self.edited.discard((first,frame));self.edited.discard((frame,last))
        a,b=self.anchors[first],self.anchors[last]
        delta=b['point']-a['point']
        length=np.linalg.norm(delta)/3
        # Use the retained outer tangents, never handles leading to the removed control.
        left=a['point']-a['incoming']
        right=b['outgoing']-b['point']
        if np.linalg.norm(left)<1e-12: left=delta
        if np.linalg.norm(right)<1e-12: right=delta
        a['outgoing']=a['point']+left/max(np.linalg.norm(left),1e-12)*length
        b['incoming']=b['point']-right/max(np.linalg.norm(right),1e-12)*length
        self.edited.add((first,last))
        self.selected=first
        self.end_edit()

    def move(self, frame, part, point):
        if self.anchors[frame]['locked']:
            return
        own=self._gesture is None
        if own: self.begin_edit()
        frames=sorted(self.anchors)
        i=frames.index(frame)
        if i: self._prepare_interval(frames[i-1],frame)
        if i<len(frames)-1: self._prepare_interval(frame,frames[i+1])
        anchor=self.anchors[frame]
        point=np.asarray(point,float)
        if part=='point':
            delta=point-anchor['point']
            anchor['incoming']=anchor['incoming']+delta
            anchor['outgoing']=anchor['outgoing']+delta
        elif anchor['kind']=='Smooth':
            other='incoming' if part=='outgoing' else 'outgoing'
            length=np.linalg.norm(anchor[other]-anchor['point'])
            direction=anchor['point']-point
            anchor[other]=anchor['point']+direction/max(1e-12,np.linalg.norm(direction))*length
        anchor[part]=point
        self.selected=frame
        self.revision+=1
        if own: self.end_edit()

    def set_anchor_kind(self, kind):
        self.begin_edit()
        self.anchors[self.selected]['kind']=kind
        self.end_edit()

    def set_locked(self, locked):
        self.begin_edit()
        self.anchors[self.selected]['locked']=bool(locked)
        self.end_edit()

    def positions(self):
        key=(self.revision,id(self.base),self.mapping)
        if getattr(self,'_positions_key',None)!=key:
            self._positions_value=self._positions()
            self._positions_key=key
        return self._positions_value

    def _positions(self):
        xy=self.base.copy()
        frames=sorted(self.anchors)
        for first,last in zip(frames[:-1],frames[1:]):
            if (first,last) not in self.edited:
                continue
            i,j=self.index[first],self.index[last]
            t=np.linspace(0,1,j-i+1)[:,None]
            a,b=self.anchors[first],self.anchors[last]
            def sample(t):
                return ((1-t)*a['point']+t*b['point']) if self.mode=='Polyline' else (
                    (1-t)**3*a['point']+3*(1-t)**2*t*a['outgoing']+3*(1-t)*t*t*b['incoming']+t**3*b['point'])
            value=sample(t)
            if self.mapping=='Project ordered' and j-i>1:
                curve=sample(np.linspace(0,1,min(512,max(64,4*(j-i+1))))[:,None])
                value=ordered_projection(self.base[i:j+1],curve)
            xy[i:j+1]=value
        for frame,anchor in self.anchors.items():
            xy[self.index[frame]]=anchor['point']
        return {f:tuple(point) for f,point in zip(self.frames,xy)}

    def set_positions(self, values, tolerance=1.):
        self.begin_edit()
        self.base=np.asarray(values,float).copy()
        locked={f:self._copy(a) for f,a in self.anchors.items() if a['locked']}
        self._rebuild_anchors(tolerance)
        for f,a in locked.items():
            self.anchors[f]=a
            self.base[self.index[f]]=a['point']
        self.end_edit()

    def changed_positions(self):
        positions=self.positions()
        return {f:p for f,p in positions.items() if f in self.added or not np.allclose(p,self.original[self.index[f]],rtol=0,atol=1e-7)}

