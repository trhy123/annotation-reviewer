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
        # FFmpeg 7 can put the last VFR picture outside the generated MP4 edit
        # list (12 packets but only 11 decoded pictures). Keep all 12 fixture
        # pictures; do not weaken the production source-picture count guard.
        '-vf', 'setpts=N+floor(N/3)', '-fps_mode', 'vfr', '-c:v', 'libx264', '-c:a', 'aac',
        '-use_editlist', '0', str(source)], check=True)
    return source


@pytest.mark.parametrize('loudness',[None, dict(target=-19,range=6,peak=-1.5)])
def test_full_export_sources_keep_pts_last_duration_and_audio(vfr, tmp_path, loudness):
    pytest.importorskip('av')
    from rendering.reviewer_render import export_annotated_video

    output = tmp_path / 'movie.mp4'
    ranges = [(2, 4), (9, 12)]
    expected = make_export_clock(shutil.which('ffmpeg'), vfr, ranges, 12, mode='source',
                                 fps=25, speed=1.25, keep_audio=True)
    export_annotated_video(vfr, pd.DataFrame(columns=['frame']), dict(width=64, height=48, fps=25),
        output, frame_ranges=ranges, playback_speed=1.25, time_policy='source', keep_audio=True, loudness=loudness,
        preset='ultrafast', display_options={'overlay_export_backend': 'Qt raster'})
    data = _probe(output)
    assert [stream['codec_type'] for stream in data['streams']] == ['video', 'audio']
    assert data['streams'][0]['time_base'] == '1/1000000'
    actual = [(int(p['pts']), int(p['duration'])) for p in data['packets'] if p['stream_index'] == 0]
    assert actual == [(pts, duration) for _, _, pts, duration in expected.frames]
    assert abs(float(data['streams'][0]['duration']) - float(data['streams'][1]['duration'])) < .025
    sidecar = json.loads(output.with_suffix('.timing.json').read_text(encoding='utf-8'))
    assert sidecar['video_sha256'] == hashlib.sha256(output.read_bytes()).hexdigest()
    assert sidecar.get('audio_normalization') == loudness
    if loudness:
        chain = expected.audio_args(vfr,loudness)
        filters = chain[chain.index('-filter_complex')+1]
        assert filters.index('concat=') < filters.index('loudnorm=I=-19:LRA=6:TP=-1.5,aresample=48000')
        assert subprocess.check_output(['ffprobe','-v','error','-select_streams','a:0','-show_entries',
            'stream=sample_rate','-of','csv=p=0',str(output)]).strip()==b'48000'
    assert [row['source_frame'] for row in sidecar['frames']] == [2, 3, 4, 9, 10, 11, 12]


def test_source_picture_count_mismatch_is_rejected(vfr):
    # A packet/container count is not permission to renumber or duplicate
    # annotations. The clock must agree with the decoded source-picture count.
    with pytest.raises(ValueError, match='different lengths'):
        make_export_clock(shutil.which('ffmpeg'), vfr, [(1, 10)], 13,
                          mode='source', fps=25, speed=1., keep_audio=False)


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


def test_cuts_outside_delayed_mono_audio_preserve_silence(tmp_path):
    import numpy as np
    from rendering.reviewer_render import export_annotated_video

    pytest.importorskip('av')
    ffmpeg = shutil.which('ffmpeg')
    if not ffmpeg or not shutil.which('ffprobe'):
        pytest.skip('Local FFmpeg and ffprobe are required')
    source = tmp_path / 'late_audio.mp4'
    subprocess.run([ffmpeg, '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=s=64x48:r=25:d=1.2',
        '-itsoffset', '0.4', '-f', 'lavfi', '-i', 'sine=frequency=660:sample_rate=48000:d=0.42',
        '-c:v', 'libx264', '-c:a', 'aac', str(source)], check=True)
    output = tmp_path / 'cuts.mp4'
    export_annotated_video(source, pd.DataFrame(columns=['frame']), dict(width=64, height=48, fps=25),
        output, frame_ranges=[(2, 5), (9, 20), (25, 28)], playback_speed=1.25, time_policy='source',
        keep_audio=True, preset='ultrafast', display_options={'overlay_export_backend': 'Qt raster'})
    timing = json.loads(output.with_suffix('.timing.json').read_text(encoding='utf-8'))
    assert timing['audio_policy'] == 'retain_first'
    samples = np.frombuffer(subprocess.check_output([ffmpeg, '-v', 'error', '-i', str(output),
        '-vn', '-ac', '1', '-ar', '48000', '-f', 'f32le', '-']), dtype='<f4')
    def level(a, b):
        return np.abs(samples[round(a*48000):round(b*48000)]).mean()

    assert level(.01, .1) < .001
    assert level(.235, .43) > .025
    assert level(.54, .615) < .001
    data = _probe(output)
    assert abs(float(data['streams'][0]['duration']) - float(data['streams'][1]['duration'])) < .025

    silent = tmp_path / 'before_audio.mp4'
    export_annotated_video(source, pd.DataFrame(columns=['frame']), dict(width=64, height=48, fps=25),
        silent, frame_ranges=[(2, 5)], time_policy='source', keep_audio=True,
        preset='ultrafast', display_options={'overlay_export_backend': 'Qt raster'})
    silence = subprocess.check_output([ffmpeg, '-v', 'error', '-i', str(silent), '-vn', '-f', 'f32le', '-'])
    assert silence and np.abs(np.frombuffer(silence, dtype='<f4')).max() < .001


def test_linked_cfr_uses_decoded_rate_times_speed_and_keeps_each_picture():
    clock = make_export_clock(None, None, [(1, 8)], 8, mode='cfr', fps=None, input_fps=50,
                              speed=0.5, keep_audio=False)
    assert clock.rate == 25
    assert [frame for frame, _, _, _ in clock.frames] == list(range(1, 9))
    assert all(duration == 40000 for _, _, _, duration in clock.frames)


def test_locked_speed_cfr_drops_pictures_with_their_source_id():
    clock = make_export_clock(None, None, [(1, 8)], 8, mode='cfr', fps=25, input_fps=25,
                              speed=2, keep_audio=False, cfr_resample=True)
    assert [frame for frame, _, _, _ in clock.frames] == [1, 3, 5, 7]
    assert clock.frames[-1][2:] == (120000, 40000)
    assert clock.metadata()['frame_mapping'] == 'drop_only'
    with pytest.raises(ValueError, match='interpolation'):
        make_export_clock(None, None, [(1, 8)], 8, mode='cfr', fps=51, input_fps=25,
                          speed=2, keep_audio=False, cfr_resample=True)


def test_interlaced_picture_uses_picture_duration_and_preserves_the_first_field(monkeypatch):
    import numpy as np
    from media import export_clock
    from rendering.export_annotations import deinterlace_source_picture

    def probe(*args, cancel=None):
        assert cancel is None
        return dict(streams=[dict(time_base='1/90000', r_frame_rate='50/1')],
                    frames=[dict(best_effort_timestamp=3600*i, duration=1800,
                                 interlaced_frame=1, top_field_first=1) for i in range(6)])
    monkeypatch.setattr(export_clock, '_probe', probe)
    clock = make_export_clock('ffmpeg', 'fields.mp4', [(1, 6)], 6, mode='source', fps=None,
                              input_fps=25, speed=2, keep_audio=False)
    assert clock.rate == 50
    assert [duration for _, _, _, duration in clock.frames] == [20000] * 6
    assert clock.scan_fields == {i: 0 for i in range(1, 7)}
    image = np.full((6, 2, 3), 128, dtype=np.uint8)
    image[0::2] = np.array([10, 30, 50], dtype=np.uint8)[:, None, None]
    frame = deinterlace_source_picture(image, 0)
    assert tuple(frame[:, 0, 0]) == (10, 20, 30, 40, 50, 50)


def test_normalized_segments_keep_sample_duration_after_speed_change(tmp_path):
    if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
        pytest.skip('Local FFmpeg and ffprobe are required')
    # More than 3 seconds triggers the streaming path in loudnorm.
    source = tmp_path/'source.mp4'
    output = tmp_path/'normalized.mp4'
    subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','color=s=64x48:r=30:d=6',
                    '-f','lavfi','-i','sine=sample_rate=48000:d=6','-c:v','libx264',
                    '-c:a','aac',str(source)],check=True)
    clock = make_export_clock(shutil.which('ffmpeg'),source,[(1,66),(91,156)],180,
                              mode='source',fps=30,speed=1.25,keep_audio=True)
    audio = clock.audio_args(source,dict(target=-24,range=7,peak=-1))
    subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','color=s=64x48:r=25:d=3.52',
                    *audio,'-c:v','libx264',str(output)],check=True)
    streams = _probe(output)['streams']
    assert len(streams)==2
    assert abs(float(streams[0]['duration'])-float(streams[1]['duration'])) < .025
    with pytest.raises(ValueError):
        clock.audio_args(source,dict(target=0,range=7,peak=-1))


def test_export_dialog_shares_speed_and_sound_and_links_fps_until_speed_edit(tmp_path):
    from types import SimpleNamespace
    from PySide6.QtCore import QSettings
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QCheckBox, QWidget, QComboBox
    from ui.file_dialogs import ExportSettingsDialog

    main = QWidget()
    main.session = SimpleNamespace(video_path=tmp_path/'field.mp4', fps=50.)
    main.video_pts_index = SimpleNamespace(pts=(0., .04, .08, .12))
    main.speed_combo = QComboBox(main)
    main.speed_combo.setEditable(True)
    main.speed_combo.setCurrentText('1')
    main.preview_audio_check = QCheckBox(main)
    settings = QSettings(str(tmp_path/'settings.ini'), QSettings.Format.IniFormat)
    settings.setValue('export/cfr_fps', 99)
    dlg = ExportSettingsDialog(settings, main)
    assert dlg.output_fps.value() == pytest.approx(25.)
    assert not dlg.output_fps.isEnabled()

    def edit(field, text):
        field.selectAll()
        QTest.keyClicks(field, text)
        field.editingFinished.emit()

    previous_speed = main.speed_combo.currentText()
    dlg.time_policy.setCurrentIndex(1)
    edit(dlg.output_fps, '12.5')
    assert dlg.export_speed.value() == pytest.approx(.5)
    assert dlg.values()['cfr_fps'] is None
    edit(dlg.export_speed, '2')
    assert dlg.export_speed.value() == 2
    assert main.speed_combo.currentText() == previous_speed
    assert dlg.output_fps.value() == pytest.approx(50.)
    edit(dlg.output_fps, '25')
    assert dlg.values()['cfr_resample']
    assert dlg.values()['cfr_fps'] == 25.
    assert dlg.export_speed.value() == 2
    assert main.speed_combo.currentText() == previous_speed
    main.speed_combo.setCurrentText('1.5')
    assert dlg.output_fps.value() == pytest.approx(37.5)
    assert not dlg.normalize_audio.isEnabled()
    dlg.export_audio.setChecked(True)
    assert not dlg.levels.isEnabled()
    dlg.normalize_audio.setChecked(True)
    assert dlg.levels.isEnabled()
    assert dlg.values()['loudness']==dict(target=-24, range=7, peak=-1)
    assert not main.preview_audio_check.isChecked()
    main.preview_audio_check.setChecked(True)
    main.preview_audio_check.setChecked(False)
    assert not dlg.export_audio.isChecked()
    dlg.close()
    main.close()


def test_field_input_exports_25p_or_keeps_50i_on_aligned_canvas(tmp_path):
    import numpy as np
    from rendering.reviewer_render import export_annotated_video
    from media.export_clock import source_scan_info
    ffmpeg = shutil.which('ffmpeg')
    if not ffmpeg or not shutil.which('ffprobe'):
        pytest.skip('Local FFmpeg and ffprobe are required')
    pytest.importorskip('av')
    source = tmp_path/'raw-fields.mp4'
    subprocess.run([ffmpeg, '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=s=64x48:r=50:d=0.48',
        '-vf', 'tinterlace=mode=interleave_top', '-flags', '+ilme+ildct', '-x264-params', 'tff=1',
        '-c:v', 'libx264', str(source)], check=True)
    assert source_scan_info(ffmpeg, source)[0] == 'i'
    for mode in ('source', 'progressive'):
        output = tmp_path/(mode+'.mp4')
        export_annotated_video(source, pd.DataFrame(columns=['frame']), dict(width=64, height=48, fps=25),
            output, frame_ranges=[(2, 8)], time_policy='source', scan_mode=mode, preset='ultrafast',
            display_options={'overlay_export_backend':'Qt raster'})
        clock = json.loads(output.with_suffix('.timing.json').read_text(encoding='utf-8'))
        assert [frame['source_frame'] for frame in clock['frames']] == list(range(2, 9))
        assert {frame['duration'] for frame in clock['frames']} == {40000}
        kind, fps = source_scan_info(ffmpeg, output)
        assert kind == ('i' if mode == 'source' else 'p')
        assert np.isclose(fps, 25.)


def test_fixed_speed_lower_cfr_keeps_vfr_audio_and_selected_picture_ids(vfr, tmp_path):
    pytest.importorskip('av')
    from rendering.reviewer_render import export_annotated_video

    output = tmp_path / 'decimated.mp4'
    ranges = [(2, 4), (9, 12)]
    expected = make_export_clock(shutil.which('ffmpeg'), vfr, ranges, 12, mode='cfr',
                                 fps=10, speed=1.25, keep_audio=True, cfr_resample=True)
    export_annotated_video(vfr, pd.DataFrame(columns=['frame']), dict(width=64, height=48, fps=25),
        output, frame_ranges=ranges, playback_speed=1.25, time_policy='cfr', cfr_fps=10,
        cfr_resample=True, keep_audio=True, preset='ultrafast',
        display_options={'overlay_export_backend': 'Qt raster'})
    clock = json.loads(output.with_suffix('.timing.json').read_text(encoding='utf-8'))
    ids = [frame['source_frame'] for frame in clock['frames']]
    assert clock['frame_mapping'] == 'drop_only'
    assert ids == [fid for fid, _, _, _ in expected.frames]
    assert len(ids) == len(set(ids)) < 7
    data = _probe(output)
    assert [stream['codec_type'] for stream in data['streams']] == ['video', 'audio']
    actual = [(int(p['pts']), int(p['duration'])) for p in data['packets'] if p['stream_index'] == 0]
    assert actual == [(pts, duration) for _, _, pts, duration in expected.frames]
    assert abs(float(data['streams'][0]['duration'])-float(data['streams'][1]['duration'])) < .025


def test_file_video_line_distinguishes_interlaced_fields_from_progressive_pictures(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from media import export_clock
    from ui.operations.file import OperationsFileMixin

    class Info(OperationsFileMixin):
        settings = SimpleNamespace(value=lambda key, fallback: fallback)
        session = SimpleNamespace(video_path=tmp_path/'source.mp4', width=64, height=48, total_frames=4, fps=50.)
        video_pts_index = SimpleNamespace(pts=(0., .04, .08, .12))

    for kind, label in [('i', '50i'), ('p', '25p')]:
        monkeypatch.setattr(export_clock, 'source_scan_info', lambda *args: (kind, None))
        assert f'25.000 ({label})' in Info().file_video_info_text()


def test_keep_source_fields_checks_export_settings_before_queue(tmp_path, monkeypatch):
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication, QDialog, QMessageBox, QWidget
    from ui.file_dialogs import ExportSettingsDialog
    from types import SimpleNamespace

    app = QApplication.instance() or QApplication([])
    main = QWidget()
    main.session = SimpleNamespace(video_path=tmp_path/'interlaced.mp4')
    main.video_rate_and_scan = lambda: (25., 'i')
    main.camera_expanded_canvas_enabled = lambda: False
    warnings = []
    monkeypatch.setattr(QMessageBox, 'warning', lambda *args: warnings.append(args[-1]))
    dialog = ExportSettingsDialog(QSettings(str(tmp_path/'export.ini'), QSettings.Format.IniFormat),
                                  main, canvas_size=(64,48))
    dialog.scan_mode.setCurrentIndex(1)
    for encoder, crop, expanded in [('mpeg4',(0,0,64,48),False),
                                    ('libx264',(0,1,64,44),False),
                                    ('libx264',(0,0,64,46),False),
                                    ('libx264',(0,0,64,48),True)]:
        main.camera_expanded_canvas_enabled = lambda: expanded
        dialog.encoder_combo.setCurrentText(encoder)
        dialog.set_crop_rect(crop)
        dialog.accept()
        assert dialog.result() != QDialog.DialogCode.Accepted
        assert 'libx264' in warnings[-1]
    dialog.scan_mode.setCurrentIndex(0)
    dialog.accept()
    assert dialog.result() == QDialog.DialogCode.Accepted
    assert len(warnings) == 4
    main.close()
