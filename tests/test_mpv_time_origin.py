import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from media.video_pts_index import VideoPtsIndex
from pathlib import Path
from ui.window import MainWindow
from media.mpv import LibMpvOpenGLRenderer, PlaybackState


class MpvTimeOriginTests(unittest.TestCase):
    def test_embedded_render_does_not_wait_for_the_video_target_time_on_the_gui_thread(self):
        library = SimpleNamespace(mpv_create=lambda: 1, mpv_initialize=lambda handle: 0)
        with (
            patch('media.mpv.ctypes.CDLL', return_value=library),
            patch.object(LibMpvOpenGLRenderer, '_setup_api'),
            patch.object(LibMpvOpenGLRenderer, 'get_string_property', return_value='auto'),
            patch.object(LibMpvOpenGLRenderer, 'set_option_string') as option,
        ):
            LibMpvOpenGLRenderer('libmpv')
        option.assert_any_call('video-timing-offset', '0')
        option.assert_any_call('hdr-reference-white', '203')
        option.assert_any_call('aid', 'no')

    def test_transport_seek_preroll_resets_for_other_files(self):
        renderer = Mock()
        LibMpvOpenGLRenderer.loadfile(renderer, Path('sample.MTS'))
        renderer.set_double_property.assert_called_with('hr-seek-demuxer-offset', 1.0)
        LibMpvOpenGLRenderer.loadfile(renderer, Path('sample.mp4'))
        renderer.set_double_property.assert_called_with('hr-seek-demuxer-offset', 0.0)

    def test_decode_status_waits_for_current_video_output(self):
        renderer = Mock()
        properties = {"path": "sample.mp4", "hwdec-current": "no", "video-out-params/pixelformat": ""}
        renderer.get_string_property.side_effect = properties.get
        renderer.get_flag_property.return_value = False
        check = lambda: LibMpvOpenGLRenderer.active_video_decoder(renderer, Path("sample.mp4"))
        self.assertEqual(check(), "")
        properties["video-out-params/pixelformat"] = "nv12"
        properties["path"] = "old.mp4"
        self.assertEqual(check(), "")
        properties["path"] = "sample.mp4"
        renderer.get_flag_property.return_value = True
        self.assertEqual(check(), "")
        renderer.get_flag_property.return_value = False
        properties["hwdec-current"] = "d3d11va-copy"
        self.assertEqual(check(), "d3d11va-copy")
        properties["hwdec-current"] = "no"
        self.assertEqual(check(), "no")

    def make_player(self, first, start):
        index = VideoPtsIndex('sample', tuple(i / 25 for i in range(100)), 25, True,
                              tuple(first + i / 25 for i in range(100)))
        player = SimpleNamespace(active_video_pts_index=lambda: index,
                                 video_pts_to_frame=index.pts_to_frame,
                                 mpv_gl_renderer=Mock(),
                                 session=SimpleNamespace(max_frame=100),
                                 playback_state=PlaybackState.PAUSED)
        player.mpv_gl_renderer.get_double_property.side_effect = lambda key: start if key == 'demuxer-start-time' else first - start
        player.mpv_gl_video_time_offset = lambda: MainWindow.mpv_gl_video_time_offset(player)
        player.mpv_gl_time_to_frame = lambda seconds, **kw: MainWindow.mpv_gl_time_to_frame(player, seconds, **kw)
        return player

    def test_real_mts_origins_do_not_advance_overlay(self):
        for first in (2., 1.744):
            player = self.make_player(first, 1.4)
            self.assertEqual(MainWindow.mpv_gl_frame_from_time(player), 1)
            for frame in (1, 2, 25, 80):
                stamp = first - 1.4 + (frame - 1) / 25
                self.assertEqual(player.mpv_gl_time_to_frame(stamp), frame)
                self.assertEqual(player.mpv_gl_time_to_frame(stamp, nearest=True), frame)
            player.canvas = SimpleNamespace(mpv_stage_time_pos=first - 1.4,
                                            mpv_stage_estimated_frame=round((first - 1.4)*25))
            self.assertEqual(MainWindow.mpv_gl_staged_frame(player), 1)

    def test_zero_origin_unchanged_and_unavailable_origin_falls_back(self):
        player = self.make_player(0., 0.)
        self.assertEqual(player.mpv_gl_time_to_frame(.4), 11)
        player.mpv_gl_renderer.get_double_property.side_effect = None
        player.mpv_gl_renderer.get_double_property.return_value = float('nan')
        self.assertEqual(player.mpv_gl_video_time_offset(), 0.)
        player.active_video_pts_index = lambda: None
        self.assertEqual(player.mpv_gl_video_time_offset(), 0.)
