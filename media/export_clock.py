"""Integer source/output timestamps and the matching audio plan for video export."""
from dataclasses import dataclass
from fractions import Fraction
import json
from pathlib import Path
import shutil
import subprocess


TIME_BASE = Fraction(1, 1_000_000)


def _probe(executable, source, selector, entries, *options):
    ffmpeg = Path(executable)
    sibling = ffmpeg.with_name('ffprobe' + ffmpeg.suffix)
    ffprobe = str(sibling) if sibling.is_file() else shutil.which('ffprobe')
    if ffprobe is None:
        raise RuntimeError('Source timing requires ffprobe from FFmpeg.')
    flags = {'creationflags': subprocess.CREATE_NO_WINDOW} if hasattr(subprocess, 'CREATE_NO_WINDOW') else {}
    result = subprocess.run([ffprobe, '-v', 'error', '-select_streams', selector, *options,
                             '-show_entries', entries, '-of', 'json', str(source)],
                            capture_output=True, encoding='utf-8', **flags)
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

    def metadata(self):
        return dict(time_policy=self.mode, output_time_base=str(TIME_BASE),
                    source_time_base=str(self.source_time_base) if self.source_time_base else None,
                    nominal_rate=str(self.rate), playback_speed=float(self.speed),
                    audio_policy='retain_first' if self.audio else 'silent', frame_mapping='one_to_one',
                    frames=[dict(source_frame=fid, source_pts=original, output_pts=pts, duration=duration)
                            for fid, original, pts, duration in self.frames])

    def audio_args(self, source):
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
        audio_input = ['-i', str(source)] if real_cuts else []
        return [*audio_input, '-filter_complex', ';'.join(filters), '-map', '0:v:0', '-map', mix, '-c:a', 'aac']


def probe_source_timing(executable, source):
    """Read exact tick boundaries including the final displayed frame duration."""
    data = _probe(executable, source, 'v:0',
                  'stream=time_base:frame=best_effort_timestamp,duration,pkt_duration',
                  '-show_streams', '-show_frames')
    records = data.get('frames', [])
    if not records or any('best_effort_timestamp' not in frame for frame in records):
        raise ValueError('The source does not have a complete frame PTS index. Choose Constant frame rate.')
    base = Fraction(data['streams'][0]['time_base'])
    source_pts = [int(frame['best_effort_timestamp']) for frame in records]
    if any(b <= a for a, b in zip(source_pts, source_pts[1:])):
        raise ValueError('The source has non-increasing frame PTS. Choose Constant frame rate.')
    last_duration = int(records[-1].get('duration') or records[-1].get('pkt_duration') or 0)
    if last_duration <= 0:
        raise ValueError('The final source frame has no duration. Choose Constant frame rate.')
    edges = [*source_pts, source_pts[-1] + last_duration]
    return base, edges


def make_export_clock(executable, source, ranges, frame_count, *, mode, fps, speed, keep_audio):
    speed = Fraction(str(speed))
    frame_ids = tuple(fid for start, end in ranges for fid in range(start, end + 1))
    if mode == 'cfr':
        if keep_audio:
            raise ValueError('Choose Source timing to keep audio.')
        rate = Fraction(str(fps)).limit_denominator(1_000_000)
        if rate <= 0:
            raise ValueError('Enter a positive constant frame rate.')
        ticks = [round(i / rate / TIME_BASE) for i in range(len(frame_ids) + 1)]
        frames = tuple((fid, None, a, b - a) for fid, a, b in zip(frame_ids, ticks, ticks[1:]))
        return ExportClock(mode, frames, rate, None, (), speed, None)
    if mode != 'source' or source is None:
        raise ValueError('Source timing requires a source video.')

    base, edges = probe_source_timing(executable, source)
    if len(edges) != frame_count + 1:
        raise ValueError('The source does not have a complete frame PTS index. Choose Constant frame rate.')
    source_pts = edges[:-1]
    frames, cuts = [], []
    offset = Fraction(0)
    for first, last in ranges:
        start, end = edges[first - 1] * base, edges[last] * base
        cuts.append((start, end))
        for i in range(first - 1, last):
            a, b = (round((offset + (edges[j] * base - start) / speed) / TIME_BASE) for j in (i, i + 1))
            if b <= a:
                raise ValueError('The selected speed exceeds the output timestamp resolution.')
            frames.append((i + 1, source_pts[i], a, b - a))
        offset += (end - start) / speed
    audio = None
    if keep_audio:
        streams = _probe(executable, source, 'a:0',
                         'stream=time_base,sample_rate,start_pts,duration_ts,channels,channel_layout', '-show_streams').get('streams', [])
        audio = streams[0] if streams else None
    # NUT stores a nominal packet duration. The MP4 muxer obtains earlier frame
    # durations from adjacent PTS, so use the exact final interval as the nominal rate.
    rate = 1 / (frames[-1][3] * TIME_BASE)
    return ExportClock(mode, tuple(frames), rate, base, tuple(cuts), speed, audio)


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
