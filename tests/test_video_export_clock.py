import hashlib
import json
import shutil
import subprocess

import pandas as pd
import pytest

from media.export_clock import make_export_clock


@pytest.fixture(scope='module', autouse=True)
def qt_application():
    from PySide6.QtWidgets import QApplication
    yield QApplication.instance() or QApplication([])


def _probe(path):
    data = subprocess.check_output(['ffprobe', '-v', 'error', '-show_streams', '-show_packets',
        '-show_entries', 'stream=codec_type,time_base,duration:packet=stream_index,pts,duration',
        '-of', 'json', str(path)])
    return json.loads(data)


@pytest.fixture
def vfr(tmp_path):
    if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
        pytest.skip('Local FFmpeg and ffprobe are required')
    source = tmp_path / 'source.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=s=64x48:r=25:d=0.48',
        '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=48000:d=0.65',
        '-vf', 'setpts=N+floor(N/3)', '-fps_mode', 'vfr', '-c:v', 'libx264', '-c:a', 'aac', str(source)], check=True)
    return source


def test_full_export_sources_keep_pts_last_duration_and_audio(vfr, tmp_path):
    pytest.importorskip('av')
    from rendering.reviewer_render import export_annotated_video

    output = tmp_path / 'movie.mp4'
    ranges = [(2, 4), (9, 12)]
    expected = make_export_clock(shutil.which('ffmpeg'), vfr, ranges, 12, mode='source',
                                 fps=25, speed=1.25, keep_audio=True)
    export_annotated_video(vfr, pd.DataFrame(columns=['frame']), dict(width=64, height=48, fps=25),
        output, frame_ranges=ranges, playback_speed=1.25, time_policy='source', keep_audio=True,
        preset='ultrafast', display_options={'overlay_export_backend': 'Qt raster'})
    data = _probe(output)
    assert [stream['codec_type'] for stream in data['streams']] == ['video', 'audio']
    assert data['streams'][0]['time_base'] == '1/1000000'
    actual = [(int(p['pts']), int(p['duration'])) for p in data['packets'] if p['stream_index'] == 0]
    assert actual == [(pts, duration) for _, _, pts, duration in expected.frames]
    assert abs(float(data['streams'][0]['duration']) - float(data['streams'][1]['duration'])) < .025
    sidecar = json.loads(output.with_suffix('.timing.json').read_text(encoding='utf-8'))
    assert sidecar['video_sha256'] == hashlib.sha256(output.read_bytes()).hexdigest()
    assert [row['source_frame'] for row in sidecar['frames']] == [2, 3, 4, 9, 10, 11, 12]


def test_failed_export_keeps_existing_output(vfr, tmp_path):
    from rendering.reviewer_render import export_annotated_video

    output = tmp_path / 'existing.mp4'
    output.write_bytes(b'existing video')
    sidecar = output.with_suffix('.timing.json')
    sidecar.write_bytes(b'existing metadata')

    def cancel(*args):
        raise RuntimeError('Stopped')

    with pytest.raises(RuntimeError, match='Stopped'):
        export_annotated_video(vfr, pd.DataFrame(columns=['frame']), dict(width=64, height=48, fps=25),
            output, time_policy='cfr', cfr_fps=20., preset='ultrafast', progress_callback=cancel,
            display_options={'overlay_export_backend': 'Qt raster'})
    assert output.read_bytes() == b'existing video'
    assert sidecar.read_bytes() == b'existing metadata'
    assert not list(tmp_path.glob('.reviewer-export-*'))
