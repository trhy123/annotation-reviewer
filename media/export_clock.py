"""Integer source/output timestamps and the matching audio plan for video export."""
from bisect import bisect_right
from dataclasses import dataclass, field
from fractions import Fraction
from functools import lru_cache
import json
import math
from pathlib import Path
import shutil
import subprocess


TIME_BASE = Fraction(1, 1_000_000)


def run_media(command, *, cancel=None, **options):
    if cancel is None:
        return subprocess.run(command, **options)
    from concurrent.futures import CancelledError
    if cancel():
        raise CancelledError()
    options.pop('capture_output')
    deadline = options.pop('timeout', None)
    if deadline is not None:
        import time
        deadline += time.monotonic()
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **options) as proc:
        try:
            while True:
                if cancel():
                    raise CancelledError()
                try:
                    out, err = proc.communicate(timeout=.15)
                    return subprocess.CompletedProcess(command, proc.returncode, out, err)
                except subprocess.TimeoutExpired:
                    if deadline is not None and time.monotonic() >= deadline:
                        raise
        except BaseException:
            proc.kill()
            proc.communicate()
            raise


def _probe(executable, source, selector, entries, *options, timeout=None, cancel=None):
    ffmpeg = Path(executable)
    sibling = ffmpeg.with_name('ffprobe' + ffmpeg.suffix)
    ffprobe = str(sibling) if sibling.is_file() else shutil.which('ffprobe')
    if ffprobe is None:
        raise RuntimeError('Source timing requires ffprobe from FFmpeg.')
    flags = {'creationflags': subprocess.CREATE_NO_WINDOW} if hasattr(subprocess, 'CREATE_NO_WINDOW') else {}
    result = run_media([ffprobe, '-v', 'error', '-select_streams', selector, *options,
                             '-show_entries', entries, '-of', 'json', str(source)],
                            capture_output=True, encoding='utf-8', timeout=timeout, cancel=cancel, **flags)
    if result.returncode:
        raise RuntimeError(f'Could not read the source timeline: {result.stderr.strip()}')
    return json.loads(result.stdout)


@dataclass(frozen=True)
class ExportClock:
    mode: str
    frames: tuple
    rate: Fraction
    source_time_base: Fraction | None
    cuts: tuple
    speed: Fraction
    audio: dict | None
    frame_mapping: str = 'one_to_one'
    scan_mode: str = 'progressive'
    scan_fields: dict = field(default_factory=dict)

    def metadata(self):
        return dict(time_policy=self.mode, output_time_base=str(TIME_BASE),
                    source_time_base=str(self.source_time_base) if self.source_time_base else None,
                    nominal_rate=str(self.rate), playback_speed=float(self.speed),
                    audio_policy='retain_first' if self.audio else 'silent', frame_mapping=self.frame_mapping,
                    scan_mode=self.scan_mode, interlaced_source_pictures=len(self.scan_fields),
                    frames=[dict(source_frame=fid, source_pts=original, output_pts=pts, duration=duration)
                            for fid, original, pts, duration in self.frames])

    def audio_args(self, source, loudness=None):
        if self.audio is None:
            return ['-map', '0:v:0', '-an']
        audio_time_base = Fraction(self.audio['time_base'])
        audio_start = int(self.audio.get('start_pts', 0)) * audio_time_base
        audio_duration = self.audio.get('duration_ts')
        audio_end = audio_start + int(audio_duration) * audio_time_base if audio_duration else None
        rate = int(self.audio['sample_rate'])
        filters, labels = [], []
        # atempo accepts a finite range. Factor the playback rate into safe stages.
        factor, tempo = self.speed, []
        while factor > 2:
            tempo.append('atempo=2')
            factor /= 2
        while factor < Fraction(1, 2):
            tempo.append('atempo=0.5')
            factor *= 2
        if factor != 1:
            tempo.append(f'atempo={float(factor):.12g}')
        real_cuts = [i for i, (start, end) in enumerate(self.cuts)
                     if end > audio_start and (audio_end is None or start < audio_end)]
        labels_by_cut = {i: f'[in{i}]' for i in real_cuts}
        if len(real_cuts) > 1:
            filters.append(f'[1:a:0]asplit={len(real_cuts)}' + ''.join(labels_by_cut.values()))
        elif real_cuts:
            labels_by_cut[real_cuts[0]] = '[1:a:0]'
        layout = self.audio.get('channel_layout')
        if not layout or layout == 'unknown':
            layout = f"{int(self.audio['channels'])}c"
        for i, (start, end) in enumerate(self.cuts):
            length = float((end - start) / self.speed)
            output = f'[cut{i}]'
            labels.append(output)
            label = labels_by_cut.get(i)
            if label is None:
                filters.append(f'anullsrc=r={rate}:cl={layout},atrim=duration={length:.9f}{output}')
                continue
            chain = [f'atrim=start={float(start):.9f}:end={float(end):.9f}',
                     f'asetpts=PTS-({float(start):.9f})/TB', f'aresample={rate}:async=1:first_pts=0',
                     *tempo, 'apad', f'atrim=duration={length:.9f}', 'asetpts=N/SR/TB']
            filters.append(label + ','.join(chain) + output)
        mix = labels[0]
        if len(labels) > 1:
            mix = '[sound]'
            filters.append(''.join(labels) + f'concat=n={len(labels)}:v=0:a=1' + mix)
        if self.mode == 'cfr':
            duration = sum(frame[3] for frame in self.frames) * TIME_BASE
            filters.append(f'{mix}apad,atrim=duration={float(duration):.9f}[timed_sound]')
            mix = '[timed_sound]'
        if loudness is not None:
            target, spread, peak = (float(loudness[key]) for key in ('target','range','peak'))
            if not (-70 <= target <= -5 and 1 <= spread <= 50 and -9 <= peak <= 0):
                raise ValueError('Invalid loudness settings.')
            # loudnorm may return uneven packet timestamps. Trim decoded samples, not those timestamps.
            samples = round(sum(frame[3] for frame in self.frames) * TIME_BASE * rate)
            filters.append(f'{mix}loudnorm=I={target:g}:LRA={spread:g}:TP={peak:g},'
                           f'aresample={rate},apad,atrim=end_sample={samples},asetpts=N/SR/TB[normalized]')
            mix = '[normalized]'
        audio_input = ['-i', str(source)] if real_cuts else []
        return [*audio_input, '-filter_complex', ';'.join(filters), '-map', '0:v:0', '-map', mix, '-c:a', 'aac']


def source_scan_info(executable, source):
    """Identify the scan format for display without scanning the whole video."""
    try:
        path = Path(source)
        info = path.stat()
        return _scan_probe(executable, path, (info.st_size, info.st_mtime_ns))
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired):
        return None, None


@lru_cache(maxsize=64)
def _scan_probe(executable, path, signature):
    data = _probe(executable, path, 'v:0',
                  'stream=field_order:frame=interlaced_frame,best_effort_timestamp_time',
                  '-read_intervals', '%+#18', '-show_frames', '-show_streams', timeout=3)
    frames = data.get('frames', [])
    flags = {int(frame['interlaced_frame']) for frame in frames if 'interlaced_frame' in frame}
    order = next(iter(data.get('streams', [])), {}).get('field_order')
    if flags:
        scan = 'mixed' if len(flags) > 1 else 'i' if flags == {1} else 'p'
    else:
        scan = 'i' if order in ('tt', 'bb', 'tb', 'bt') else 'p' if order == 'progressive' else None
    pts = tuple(float(frame['best_effort_timestamp_time']) for frame in frames if 'best_effort_timestamp_time' in frame)
    return scan, decoded_picture_rate(pts, 0) if len(pts) >= 2 and pts[-1] > pts[0] else None


def decoded_picture_rate(pts, fallback):
    """Estimate the rate of pictures in a completed index, not packets or fields."""
    if len(pts) >= 2:
        duration = (pts[-1] - pts[0]) + (pts[-1] - pts[-2])
        if math.isfinite(duration) and duration > 0:
            return len(pts) / duration
    fallback = float(fallback or 0)
    return fallback if math.isfinite(fallback) and fallback > 0 else 25.


def _probe_source_pictures(executable, source, cancel=None):
    data = _probe(executable, source, 'v:0',
                  'stream=time_base:frame=best_effort_timestamp,duration,pkt_duration,interlaced_frame,top_field_first',
                  '-show_streams', '-show_frames', cancel=cancel)
    records = data.get('frames', [])
    if not records or any('best_effort_timestamp' not in frame for frame in records):
        raise ValueError('The source does not have a complete decoded picture timeline.')
    base = Fraction(data['streams'][0]['time_base'])
    source_pts = [int(frame['best_effort_timestamp']) for frame in records]
    if any(b <= a for a, b in zip(source_pts, source_pts[1:])):
        raise ValueError('The source has non-increasing picture timestamps.')

    def duration(record):
        return int(record.get('duration') or record.get('pkt_duration') or 0)

    last_duration = duration(records[-1])
    if last_duration <= 0:
        raise ValueError('The final source picture has no duration.')
    fields = {i: 0 if int(record.get('top_field_first', 0)) else 1
              for i, record in enumerate(records, 1) if int(record.get('interlaced_frame', 0))}
    # Paired-field streams can advertise one field's duration for a whole
    # decoded picture. Correct the final interval when adjacent fields agree.
    if (len(records) > 1 and len(records) in fields and len(records)-1 in fields
            and duration(records[-2]) == last_duration
            and source_pts[-1] - source_pts[-2] == 2 * last_duration):
        last_duration *= 2
    return base, [*source_pts, source_pts[-1] + last_duration], fields


def probe_source_timing(executable, source, cancel=None):
    """Read exact tick boundaries including the final displayed picture."""
    base, edges, _ = _probe_source_pictures(executable, source, cancel)
    return base, edges


def make_export_clock(executable, source, ranges, frame_count, *, mode, fps, speed, keep_audio,
                      input_fps=25., cfr_resample=False, scan_mode='progressive'):
    speed = Fraction(str(speed)).limit_denominator(1_000_000)
    if speed <= 0:
        raise ValueError('Export speed must be positive.')
    if mode not in ('source', 'cfr') or scan_mode not in ('progressive', 'source'):
        raise ValueError('Unknown export timing or scan mode.')
    frame_ids = tuple(fid for start, end in ranges for fid in range(start, end + 1))
    if not frame_ids or frame_ids[0] < 1 or frame_ids[-1] > frame_count:
        raise ValueError('The export range is outside the decoded picture timeline.')
    if source is None:
        if mode == 'source':
            raise ValueError('Source timing requires a source video.')
        source_base, fields = None, {}
        base = 1 / Fraction(str(input_fps)).limit_denominator(1_000_000)
        edges = range(frame_count + 1)
    else:
        base, edges, fields = _probe_source_pictures(executable, source)
        source_base = base
        if len(edges) != frame_count + 1:
            raise ValueError('The decoded picture timeline and annotation frame index have different lengths.')
    cuts = tuple((edges[first - 1]*base, edges[last]*base) for first, last in ranges)
    elapsed = [Fraction(0)]
    for fid in frame_ids:
        elapsed.append(elapsed[-1] + (edges[fid] - edges[fid-1])*base/speed)

    mapping = 'one_to_one'
    if mode == 'source':
        ticks = [round(point/TIME_BASE) for point in elapsed]
        rate = 1 / ((ticks[-1] - ticks[-2]) * TIME_BASE) if ticks[-1] > ticks[-2] else Fraction(0)
    else:
        source_rate = frame_count / ((edges[-1] - edges[0])*base)
        rate = source_rate*speed if fps is None else Fraction(str(fps)).limit_denominator(1_000_000)
        if rate <= 0:
            raise ValueError('Enter a positive constant frame rate.')
        if cfr_resample:
            if rate > source_rate*speed + Fraction(1, 10_000):
                raise ValueError('Output FPS would require interpolation at this speed.')
            count = math.ceil(elapsed[-1]*rate)
            indexes = [bisect_right(elapsed, i/rate)-1 for i in range(count)]
            if len(set(indexes)) != count:
                raise ValueError('Output FPS would require interpolation in part of this range. Lower FPS or choose Source timing.')
            mapping = 'drop_only' if count < len(frame_ids) else mapping
            frame_ids = tuple(frame_ids[i] for i in indexes)
        elif keep_audio and source is not None:
            if any(abs(point-i/rate) > Fraction(1, 1000) for i, point in enumerate(elapsed)):
                raise ValueError('This uneven timeline needs Source timing or a lower FPS at a fixed speed to keep audio synchronized.')
        ticks = [round(i/rate/TIME_BASE) for i in range(len(frame_ids)+1)]
    if any(b <= a for a,b in zip(ticks,ticks[1:])):
        raise ValueError('The selected speed exceeds the output timestamp resolution.')
    frames = tuple((fid, edges[fid-1] if source_base else None, a, b-a)
                   for fid,a,b in zip(frame_ids,ticks,ticks[1:]))
    audio = None
    if keep_audio and source is not None:
        streams = _probe(executable, source, 'a:0',
                         'stream=time_base,sample_rate,start_pts,duration_ts,channels,channel_layout', '-show_streams').get('streams', [])
        audio = streams[0] if streams else None
    selected_fields = {fid: fields[fid] for fid in frame_ids if fid in fields}
    if scan_mode == 'source' and selected_fields and (
            len(selected_fields) != len(frame_ids) or len(set(selected_fields.values())) != 1):
        raise ValueError('Mixed scan types or field order require Progressive export.')
    return ExportClock(mode, frames, rate, source_base, cuts, speed, audio, mapping, scan_mode, selected_fields)


class TimestampedFrames:
    def __init__(self, pipe, width, height, rate):
        import av

        self.av = av
        self.container = av.open(pipe, 'w', format='nut')
        self.stream = self.container.add_stream('rawvideo', rate=rate)
        self.stream.width, self.stream.height, self.stream.pix_fmt = width, height, 'bgr24'
        self.stream.time_base = self.stream.codec_context.time_base = TIME_BASE

    def write(self, bgr, pts):
        frame = self.av.VideoFrame.from_ndarray(bgr, format='bgr24')
        frame.pts, frame.time_base = pts, TIME_BASE
        for packet in self.stream.encode(frame):
            self.container.mux(packet)

    def close(self):
        if self.container is not None:
            container, self.container = self.container, None
            try:
                for packet in self.stream.encode(None):
                    container.mux(packet)
            finally:
                container.close()
