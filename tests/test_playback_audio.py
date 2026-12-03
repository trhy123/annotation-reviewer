from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from media.mpv import LibMpvOpenGLRenderer, MPV_FORMAT_STRING, PlaybackState
from ui.playback_audio import PlaybackAudio


class PlaybackAudioTests(unittest.TestCase):
    def test_mpv_speed_is_written_with_string_format(self):
        renderer = LibMpvOpenGLRenderer.__new__(LibMpvOpenGLRenderer)
        renderer.handle = object()
        renderer.lib = Mock()
        renderer.lib.mpv_set_property.return_value = 0
        renderer.set_speed(1.5)
        self.assertEqual(renderer.lib.mpv_set_property.call_args.args[1:3], (b"speed", MPV_FORMAT_STRING))
        self.assertEqual(renderer.lib.mpv_set_property.call_args.args[3]._obj.value, b"1.5")

    def test_reverse_audio_seeks_once_and_switches_back_to_forward(self):
        w = SimpleNamespace(
            playback_state=PlaybackState.PLAYING, session=SimpleNamespace(video_path=Path("clip.mp4")),
            timeline_seek_resume_intent=None, current_frame=50, reverse_playback_active=Mock(return_value=True),
            playback_speed=lambda: 1.5, playback_preserves_every_frame=lambda: False,
            frame_to_video_pts=lambda frame: (frame - 1) / 25,
            resolve_libmpv_path=lambda: "libmpv-test", active_video_pts_index=lambda: None,
            preview_volume_spin=Mock(), statusBar=Mock())
        w.preview_volume_spin.value.return_value = 40
        with patch("ui.playback_audio.QTimer"), patch("ui.playback_audio.LibMpvOpenGLRenderer") as create:
            player = create.return_value
            player.get_double_property.return_value = 1.92
            player.get_string_property.return_value = "wasapi"
            audio = PlaybackAudio(w)
            audio.update()
            w.current_frame = 49
            audio.update()
            self.assertEqual(create.call_args.kwargs["options"]["play-direction"], "backward")
            player.seek_pts.assert_called_once_with(1.92)
            player.set_speed.assert_called_once_with(1.5)
            w.current_frame = 48
            audio.update()
            player.seek_pts.assert_called_once()
            audio.pause()
            w.reverse_playback_active.return_value = False
            audio.update()
            w.current_frame = 49
            audio.update()
            player.set_string_property.assert_called_once_with("play-direction", "forward")
            self.assertEqual(player.seek_pts.call_count, 2)
