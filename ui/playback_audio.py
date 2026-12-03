"""Synchronize a separate libmpv audio stream to presented video frames."""
from __future__ import annotations

import math
import time

from PySide6.QtCore import QTimer

from app.i18n import tr
from media.mpv import LibMpvOpenGLRenderer, PlaybackState


class PlaybackAudio:
    def __init__(self, window):
        self.window = window
        self.player = None
        self.source = None
        self.failed_source = None
        self.playing = False
        self.frame = None
        self.last_advance = 0.0
        self.last_sync = 0.0
        self.last_pts = None
        self.rate = None
        self.volume = None
        self.reverse = None
        self.timer = QTimer(window)
        self.timer.setInterval(60)
        self.timer.timeout.connect(self.update)

    def configure(self):
        w = self.window
        enabled = w.preview_audio_check.isChecked()
        w.preview_volume_spin.setEnabled(enabled)
        if enabled and w.playback_state == PlaybackState.PLAYING:
            self.timer.start()
        else:
            self.timer.stop()
            self.pause()
        if not enabled:
            self.close()

    def pause(self):
        self.frame = None
        self.last_pts = None
        if self.playing:
            try:
                self.player.set_paused(True)
                self.playing = False
            except RuntimeError:
                self.close()

    def close(self):
        self.timer.stop()
        if self.player is not None:
            self.player.close()
            self.player = None
        self.source = None
        self.failed_source = None
        self.playing = False
        self.frame = self.rate = self.volume = self.last_pts = self.reverse = None

    def update(self):
        w = self.window
        if (w.playback_state != PlaybackState.PLAYING
                or w.timeline_seek_resume_intent is not None or not w.session.video_path):
            self.pause()
            return
        now = time.monotonic()
        frame = int(w.current_frame)
        source = w.session.video_path
        if source == self.failed_source:
            return
        if self.frame is None:
            self.frame = frame
            return
        if frame == self.frame:
            if self.playing and now - self.last_advance > max(.3, 3 * w.playback_interval_sec()):
                self.pause()
            return
        reverse = w.reverse_playback_active()
        direction = "backward" if reverse else "forward"
        direction_changed = self.reverse != reverse
        discontinuity = (frame - self.frame) * (-1 if reverse else 1) < 0
        self.frame = frame
        pts = w.frame_to_video_pts(frame)
        rate = w.playback_speed()
        if (w.playback_preserves_every_frame() and self.last_pts is not None
                and not discontinuity and not direction_changed and now > self.last_advance):
            measured = min(rate, max(.01, abs(pts - self.last_pts) / (now - self.last_advance)))
            rate = .7 * (self.rate or measured) + .3 * measured
        self.last_pts, self.last_advance = pts, now
        try:
            if self.source != source:
                if self.player is not None:
                    self.player.close()
                    self.player = None
                dll = w.resolve_libmpv_path()
                if not dll:
                    raise RuntimeError("libmpv")
                self.player = LibMpvOpenGLRenderer(dll, options={
                    "vo": "null", "vid": "no", "aid": "auto", "audio-pitch-correction": "yes",
                    "af": "scaletempo2=min-speed=0.01:max-speed=100",
                    "audio-buffer": ".15", "play-direction": direction,
                    "cache": "yes", "demuxer-max-bytes": "16MiB", "demuxer-max-back-bytes": "8MiB",
                })
                self.source = source
                self.reverse = reverse
                self.rate = self.volume = None
                self.playing = False
                self.player.loadfile(source)
            elif direction_changed:
                self.player.set_paused(True)
                self.player.set_string_property("play-direction", direction)
                self.reverse = reverse
                self.playing = False
            volume = w.preview_volume_spin.value()
            if volume != self.volume:
                self.player.set_double_property("volume", volume)
                self.volume = volume
            if self.rate is None or abs(rate - self.rate) >= .03:
                self.player.set_speed(rate)
                self.rate = rate
            audio_pts = self.player.get_double_property("time-pos")
            if not math.isfinite(audio_pts) and not self.playing:
                # The audio-only player still needs to finish opening the file.
                return
            if not self.playing and self.player.get_string_property("current-ao") == "null":
                raise RuntimeError("No audio output device")
            index = w.active_video_pts_index()
            start = self.player.get_double_property("demuxer-start-time")
            if index is not None and index.raw_pts and math.isfinite(start):
                pts += index.raw_pts[0] - start
            if not self.playing or discontinuity or (now - self.last_sync > .3 and abs(audio_pts - pts) > .18):
                self.player.seek_pts(pts)
                self.last_sync = now
            if not self.playing:
                self.player.set_paused(False)
                self.playing = True
        except (OSError, RuntimeError):
            self.close()
            self.failed_source = source
            w.statusBar().showMessage(tr("Preview audio unavailable in the selected libmpv runtime."), 6000)
