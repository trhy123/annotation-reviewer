"""Analysis clocks tied to decoded source pictures and independent of Camera."""
import hashlib
from pathlib import Path

import numpy as np


def source_video_fingerprint(path):
    """Identify the source from its size and byte samples in three locations."""
    with Path(path).open('rb') as stream:
        size = stream.seek(0, 2)
        digest = hashlib.sha256(str(size).encode())
        for offset in (0, size // 2, max(0, size - 65536)):
            stream.seek(offset)
            digest.update(stream.read(65536))
    return digest.hexdigest()


def resolve_analysis_timeline(metadata, camera_review=None, *, confirmed_cfr_fps=None,
                              registered_timeline=None):
    """Validate clocks for the same decoded pictures without rebasing spatial coordinates."""
    video = metadata.get('info_video') or {}
    source = metadata.get('geometry_timeline') or {}
    embedded = video.get('geometry_timeline') or {}
    review = (camera_review or {}).get('timeline') or {}
    registered = registered_timeline or {}
    clocks = (source, embedded, review, registered)
    exact = [clock for clock in clocks if clock.get('pts_us')]
    if exact:
        times = exact[0]['pts_us']
        for clock in exact:
            pts = clock['pts_us']
            if (any(type(t) is not int for t in pts) or pts[0] != 0
                    or any(b <= a for a, b in zip(pts, pts[1:]))
                    or clock.get('decoded_picture_count', len(pts)) != len(pts)
                    or (clock.get('end_us') is not None
                        and (type(clock['end_us']) is not int or clock['end_us'] <= pts[-1]))):
                raise ValueError('Invalid decoded-picture PTS or count in analysis timeline.')
            if list(pts) != list(times):
                raise ValueError('Decoded-picture PTS sources conflict.')
        timeline = dict(exact[0])
        for key in ('video_sample_sha256', 'width', 'height', 'decoded_picture_count', 'end_us'):
            providers = (*clocks, video) if key in ('video_sample_sha256', 'width', 'height') else exact
            known = {clock[key] for clock in providers if clock.get(key)}
            if len(known) > 1:
                raise ValueError(f'Analysis timeline sources conflict on {key}.')
            if known:
                timeline[key] = known.pop()
    else:
        timeline = dict(review or source or embedded or registered)
    fps = float(timeline.get('fps') or video.get('fps') or metadata.get('fps') or 0.)
    timestamp_source = 'pts' if exact else 'fps_derived' if fps > 0 else 'frame_index'
    if confirmed_cfr_fps is not None:
        rate = float(confirmed_cfr_fps)
        if not np.isfinite(rate) or rate <= 0:
            raise ValueError('Confirmed decoded-picture FPS must be finite and positive.')
        if not exact:
            fps = rate
            timestamp_source = 'user_confirmed_cfr'
    timeline.update(fps=fps if np.isfinite(fps) and fps > 0 else 0.,
                    timestamp_source=timestamp_source,
                    rate_verified=timestamp_source in ('pts', 'user_confirmed_cfr'))
    return timeline
