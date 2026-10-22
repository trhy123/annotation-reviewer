from __future__ import annotations
from PySide6.QtCore import QPoint
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from PySide6.QtWidgets import QMessageBox
from pathlib import Path
from core.reviewer_core import safe_float
from core.reviewer_core import safe_int
from typing import Any
from media.video_pts_index import VideoPtsIndex
from media.video_pts_index import request_video_pts_index
from media.video_timeline import begin_video_timeline
from media.video_timeline import get_video_timeline
from media.video_timeline import session_has_picture_refs
from media.video_frame_reader import OrdinalVideoCapture
import cv2
import json
import math
import os
import shutil
import subprocess
import time
from app.config import expand_portable_path
from app.paths import bundled_candidate
from media.decoding import hidden_subprocess_kwargs, resolve_ffprobe_executable
from media.mpv import LibMpvOpenGLRenderer, PlaybackState, resolve_libmpv_library
from ui.browse_history import browse_navigation
from ui.help_text import help_message


class PlaybackMixin:
    def set_playback_state(self, state: PlaybackState) -> None:
        previous = getattr(self, "playback_state", None)
        self.playback_state = state
        preview = getattr(self, 'seek_thumbnail', None)
        if preview is not None and state != PlaybackState.PAUSED:
            preview.worker.allow_background(False)
        self.sync_play_button_state()
        if (
            previous != state
            and hasattr(self, "profiler_records")
            and self.profiler_enabled()
        ):
            previous_name = previous.name if isinstance(previous, PlaybackState) else "NONE"
            self.profiler_records.append(
                f"playback state: {previous_name} -> {state.name}"
            )

    def playback_resume_intent(self) -> bool:
        """Return the durable play intent across transient seek states."""
        if self.playback_state == PlaybackState.PLAYING:
            return True
        if (
            self.mpv_gl_pending_frame is not None
            and self.mpv_gl_pending_return_state == PlaybackState.PLAYING
        ):
            return True
        if (
            self.exact_paused_pending_frame is not None
            and self.exact_paused_return_state == PlaybackState.PLAYING
        ):
            return True
        return bool(self.timeline_seek_resume_intent)

    def sync_play_button_state(self) -> None:
        if not hasattr(self, "play_btn"):
            return
        self.play_btn.setText("||" if self.playback_resume_intent() else "▷")

    def playback_is_running(self) -> bool:
        return self.playback_resume_intent()

    def playback_metrics_visible(self) -> bool:
        label = getattr(self, 'playback_rate_label', None)
        return bool(label is not None and label.isVisible() and not label.visibleRegion().isEmpty()
                    and self.isActiveWindow() and self.playback_no_drop_check.isChecked()
                    and self.playback_is_running())

    def note_video_presented(self) -> None:
        if not self.playback_metrics_visible():
            return
        frame = self.canvas.overlay_frame_id
        if frame is None:
            return
        if not getattr(self, '_playback_rate_started', 0.):
            self._playback_rate_started = time.perf_counter()
            self._playback_rate_count = 0
            self._playback_rate_last = frame
        elif self._playback_rate_last != frame:
            self._playback_rate_count += 1
            self._playback_rate_last = frame

    def refresh_playback_rate(self) -> None:
        if not self.playback_metrics_visible():
            self._playback_rate_started = 0.
            self.playback_rate_label.clear()
            return
        now = time.perf_counter()
        started = getattr(self, '_playback_rate_started', 0.)
        if not started or now <= started:
            self.playback_rate_label.setText('— fps / —×')
            return
        fps = self._playback_rate_count / (now - started)
        self.playback_rate_label.setText(f'{fps:.2f} fps / {fps / max(.001, float(self.session.fps)):.2f}×')
        self._playback_rate_started = now
        self._playback_rate_count = 0

    def fallback_video_pts_index(self) -> VideoPtsIndex | None:
        path = self.session.video_path
        if path is None:
            return None
        return VideoPtsIndex.fallback(
            Path(path),
            nominal_fps=safe_float(self.session.fps, 25.0),
            frame_count=int(self.session.max_frame),
        )

    def active_video_pts_index(self) -> VideoPtsIndex | None:
        path = self.session.video_path
        index = self.video_pts_index
        if path is not None and index is not None:
            try:
                if Path(index.video_path).resolve() == Path(path).resolve():
                    return index
            except Exception:
                pass
        return self.fallback_video_pts_index()

    def frame_to_video_pts(self, frame: int) -> float:
        index = self.active_video_pts_index()
        if index is not None:
            return index.frame_to_pts(frame)
        fps = safe_float(self.session.fps, 25.0)
        if not math.isfinite(fps) or fps <= 0:
            fps = 25.0
        return max(0.0, (max(1, int(frame)) - 1) / fps)

    def frame_to_video_seek_pts(self, frame: int) -> float:
        index = self.active_video_pts_index()
        if index is not None:
            return index.frame_to_seek_pts(frame)
        fps = safe_float(self.session.fps, 25.0)
        if not math.isfinite(fps) or fps <= 0:
            fps = 25.0
        base = max(0.0, (max(1, int(frame)) - 1) / fps)
        return base + min(0.001, 0.02 / fps)

    def video_pts_to_frame(self, seconds: float, *, nearest: bool = False) -> int:
        index = self.active_video_pts_index()
        if index is not None:
            return max(
                1,
                min(int(index.pts_to_frame(seconds, nearest=nearest)), self.session.max_frame),
            )
        fps = safe_float(self.session.fps, 25.0)
        if not math.isfinite(fps) or fps <= 0:
            fps = 25.0
        position = max(0.0, float(seconds)) * fps
        offset = int(round(position)) if nearest else int(math.floor(position + 1e-7))
        return max(1, min(offset + 1, self.session.max_frame))

    def start_video_pts_index_build(self, path: Path, *, retry: bool = False) -> None:
        self.video_pts_generation += 1
        generation = int(self.video_pts_generation)
        self.video_pts_index = None
        self.video_pts_build_started_at = time.perf_counter()
        self._timeline_index_error = ''
        if not retry:
            self.video_pts_future = None
            self._pending_index_outputs = []
            self._pending_boutlist_updates = []
            self._pending_index_output_document = None
            self._pending_boutlist_document = None
            self.video_pts_poll_timer.stop()
            for name in ('_camera_timeline_base', '_camera_timeline_last', '_camera_picture_refs'):
                if hasattr(self, name):
                    delattr(self, name)
        ffprobe_text = (
            self.decoder_ffprobe_edit.text().strip()
            if hasattr(self, "decoder_ffprobe_edit")
            else str(self.settings.value("decoder/ffprobe_path", "ffprobe"))
        )
        ffmpeg_text = (
            self.decoder_ffmpeg_edit.text().strip()
            if hasattr(self, "decoder_ffmpeg_edit")
            else str(self.settings.value("decoder/ffmpeg_path", "ffmpeg"))
        )
        ffprobe = resolve_ffprobe_executable(ffprobe_text, ffmpeg_text)
        if not ffprobe:
            self.video_pts_index = self.fallback_video_pts_index()
            self._timeline_index_error = help_message('timeline.ffprobe_missing')
            return
        self.video_pts_future_generation = generation
        self.video_pts_future = request_video_pts_index(
            Path(path),
            ffprobe_path=str(ffprobe),
            nominal_fps=safe_float(self.session.fps, 25.0),
            expected_frames=int(self.session.max_frame),
        )
        book = get_video_timeline(path) if retry else None
        if book is not None:
            # Keep identities captured by preview readers and pending edits.
            book.future = self.video_pts_future
        else:
            begin_video_timeline(path, self.session.fps, self.video_pts_future)
        self.video_pts_poll_timer.setInterval(80)
        if not self.video_pts_poll_timer.isActive():
            self.video_pts_poll_timer.start()

    def defer_until_picture_index(self, action: str) -> bool:
        book = get_video_timeline(self.session.video_path)
        if (book is None or book.active) and not session_has_picture_refs(self.session):
            return False
        pending = getattr(self, '_pending_index_outputs', [])
        origin = (self.session, getattr(self.session, '_document_generation', 0))
        previous = getattr(self, '_pending_index_output_document', None)
        if previous is None or previous[0] is not origin[0] or previous[1] != origin[1]:
            pending = []
        self._pending_index_output_document = origin
        if action not in pending:
            pending.append(action)
        self._pending_index_outputs = pending
        future = book.future if book is not None else None
        if future is None or future.cancelled() or (future.done() and future.exception() is not None):
            self.start_video_pts_index_build(Path(self.session.video_path), retry=True)
        elif self.video_pts_future is None:
            # A restored or newly committed command may still carry references
            # after the shared index was published. Reconcile before output.
            self.video_pts_future = future
            self.video_pts_future_generation = self.video_pts_generation
            self.video_pts_poll_timer.setInterval(80)
            self.video_pts_poll_timer.start()
        if getattr(self, '_timeline_index_error', ''):
            QMessageBox.warning(self, 'Frame mapping pending',
                help_message('timeline.recovery_advice', v0=self._timeline_index_error))
        self.statusBar().showMessage(help_message('timeline.output_waiting'), 8000)
        return True

    def render_mode(self) -> str:
        if hasattr(self, "render_mode_combo"):
            return self.render_mode_combo.currentText().strip().lower()
        return str(self.settings.value("playback/render_mode", "mpv_gl")).strip().lower()

    def native_playback_enabled(self) -> bool:
        return self.render_mode() in {"mpv_native", "mpv_gl"} and not self.reverse_playback_active()

    def playback_frame_policy(self) -> str:
        if hasattr(self, "playback_no_drop_check"):
            return "complete" if self.playback_no_drop_check.isChecked() else "speed"
        value = str(self.settings.value("playback/frame_policy", "speed")).strip().lower()
        return "complete" if value in {"complete", "no_drop", "no-frame-drop"} else "speed"

    def playback_preserves_every_frame(self) -> bool:
        book = get_video_timeline(self.session.video_path)
        # Pending edits must refer to the decoded picture, including during playback.
        if book is not None and not book.active:
            return True
        return self.playback_frame_policy() == "complete"

    def apply_native_playback_policy(self) -> None:
        value = "no" if self.playback_preserves_every_frame() else "decoder+vo"
        if self.mpv_gl_playback_enabled() and self.mpv_gl_renderer is not None and self.mpv_available:
            try:
                self.mpv_gl_renderer.command("set", "framedrop", value)
            except Exception as exc:
                self.statusBar().showMessage(f"mpv_gl frame policy failed: {exc}", 4000)
            return
        if self.mpv_native_window_enabled() and self.mpv_available:
            self.mpv_command(["set_property", "framedrop", value], tries=1)

    def ensure_mpv_gl_correct_speed_video_surface(self, *, force: bool = False) -> bool:
        """Repair a stale retained/exact surface while native playback is live."""
        if (
            not self.mpv_gl_playback_enabled()
            or not self.mpv_available
            or self.mpv_gl_renderer is None
            or self.playback_state != PlaybackState.PLAYING
            or self.playback_preserves_every_frame()
            or self.reverse_playback_active()
            or self.mpv_gl_pending_frame is not None
            or self.exact_paused_pending_frame is not None
            or self.mpv_gl_correct_speed_warmup_frame is not None
        ):
            return False
        now = time.perf_counter()
        surface_stale = bool(
            not getattr(self.canvas, "mpv_direct_render", False)
            or getattr(self.canvas, "exact_paused_video_active", False)
            or self.mpv_gl_resume_after_seek
        )
        periodic_check_due = bool(
            force
            or surface_stale
            or now - float(self.mpv_gl_correct_speed_health_check_at or 0.0) >= 0.25
        )
        if not periodic_check_due:
            return False
        self.mpv_gl_correct_speed_health_check_at = now
        repaired = False
        if self.mpv_gl_resume_after_seek:
            # Once PLAYING is authoritative and no seek/warmup remains, this
            # flag is an orphan from an interrupted resume path. Leaving it
            # set suppresses the direct video surface while GUI-driven
            # overlays continue advancing.
            self.mpv_gl_resume_after_seek = False
            repaired = True
        if getattr(self.canvas, "exact_paused_video_active", False):
            self.canvas.set_exact_paused_video_active(False, request_update=False)
            repaired = True
        if not getattr(self.canvas, "mpv_direct_render", False):
            self.canvas.set_mpv_direct_render(True)
            repaired = True
        try:
            unexpectedly_paused = bool(
                self.mpv_gl_renderer.get_flag_property("pause")
            )
        except Exception:
            unexpectedly_paused = False
        if unexpectedly_paused:
            self.native_set_paused(False)
            repaired = True
        if repaired:
            self.canvas.update()
            if self.profiler_enabled():
                self.profiler_records.append(
                    "mpv correct-speed surface repaired: "
                    f"frame={int(self.current_frame)}"
                )
        return repaired

    def playback_frame_policy_changed(self, policy: str, checked: bool) -> None:
        if not checked:
            return
        normalized = "complete" if str(policy).strip().lower() == "complete" else "speed"
        if hasattr(self, "playback_no_drop_check") and hasattr(self, "playback_correct_speed_check"):
            self.playback_no_drop_check.blockSignals(True)
            self.playback_correct_speed_check.blockSignals(True)
            self.playback_no_drop_check.setChecked(normalized == "complete")
            self.playback_correct_speed_check.setChecked(normalized == "speed")
            self.playback_no_drop_check.blockSignals(False)
            self.playback_correct_speed_check.blockSignals(False)
        self.apply_native_playback_policy()
        if self.playback_is_running():
            self.play_start_time = time.perf_counter()
            self.play_start_frame = int(self.current_frame)
            self.play_last_target = int(self.current_frame)
            self.play_next_due_time = time.perf_counter() + self.playback_interval_sec()
            if self.native_playback_enabled():
                self.mpv_gl_resume_after_seek = False
                if self.mpv_gl_playback_enabled() and hasattr(self, "canvas"):
                    self.canvas.set_mpv_direct_render(normalized == "speed")
                self.native_set_paused(normalized == "complete")
        self.statusBar().showMessage(
            "Playback policy: no frame drop; playback may slow down."
            if normalized == "complete"
            else "Playback policy: correct speed; late frames may be skipped.",
            4000,
        )

    def reverse_playback_active(self) -> bool:
        return bool(hasattr(self, "reverse_play_check") and self.reverse_play_check.isChecked())

    def sync_reverse_playback_state(self) -> None:
        if not hasattr(self, "reverse_play_check"):
            return
        self.reverse_play_check.setEnabled(True)

    def reverse_playback_changed(self, _state: int) -> None:
        if not hasattr(self, "reverse_play_check"):
            return
        if getattr(self, "_loading_display_settings", False):
            return
        running = self.playback_is_running()
        self.reverse_playback_warmup = bool(running and self.reverse_playback_active())
        self.stop_decode_worker()
        self.cancel_exact_paused_request(clear_visible=False)
        self.clear_mpv_gl_pending_seek()
        self.mpv_gl_correct_speed_warmup_timer.stop()
        self.mpv_gl_correct_speed_warmup_frame = None
        self.native_set_paused(True)
        self.mpv_gl_resume_after_seek = False
        if self.reverse_playback_active():
            self.canvas.set_mpv_direct_render(False)
            if self.mpv_native_window_enabled():
                self.canvas.set_native_video_mode(False)
                self.show_canvas_surface()
        elif self.mpv_native_window_enabled():
            self.apply_render_mode()
        if running:
            self.set_playback_state(PlaybackState.PLAYING)
            self.play_start_time = time.perf_counter()
            self.play_start_frame = int(self.current_frame)
            self.play_last_target = int(self.current_frame)
            self.play_next_due_time = time.perf_counter() + self.playback_interval_sec()
            if self.reverse_playback_active():
                self.start_decode_worker(max(1, int(self.current_frame)-1), direction=-1)
            elif self.native_playback_enabled():
                if not self.mpv_available and self.session.video_path is not None:
                    self.start_native_player(Path(self.session.video_path))
                self.native_seek_frame(int(self.current_frame))
                self.canvas.set_mpv_direct_render(not self.playback_preserves_every_frame())
                self.native_set_paused(self.playback_preserves_every_frame())
                self.set_playback_state(PlaybackState.PLAYING)
            else:
                self.start_decode_worker(int(self.current_frame) + 1)
            self.timer.start()

    def mpv_gl_playback_enabled(self) -> bool:
        return self.render_mode() == "mpv_gl"

    def mpv_native_window_enabled(self) -> bool:
        return self.render_mode() == "mpv_native"

    def resolve_mpv_executable(self) -> str | None:
        text = self.mpv_path_edit.text().strip() if hasattr(self, "mpv_path_edit") else str(self.settings.value("playback/mpv_path", "mpv"))
        if not text:
            text = "mpv"
        path = bundled_candidate(expand_portable_path(text))
        if path.suffix.lower() in {".dll", ".dylib", ".so"}:
            return None
        if path.is_file():
            return str(path)
        found = shutil.which(text) if Path(text).name == text else None
        return found or None

    def resolve_libmpv_path(self) -> str | None:
        text = self.libmpv_path_edit.text().strip() if hasattr(self, "libmpv_path_edit") else str(self.settings.value("playback/libmpv_path", ""))
        mpv_text = self.mpv_path_edit.text().strip() if hasattr(self, "mpv_path_edit") else str(self.settings.value("playback/mpv_path", "mpv"))
        return resolve_libmpv_library(expand_portable_path(text), expand_portable_path(mpv_text))

    def mpv_command(self, command: list[Any], *, tries: int = 5) -> bool:
        if not self.mpv_pipe_path:
            return False
        payload = json.dumps({"command": command}, ensure_ascii=False) + "\n"
        for _ in range(max(1, tries)):
            try:
                with open(self.mpv_pipe_path, "w", encoding="utf-8", buffering=1) as pipe:
                    pipe.write(payload)
                return True
            except Exception:
                time.sleep(0.04)
        return False

    def stop_mpv_gl_player(self) -> None:
        if hasattr(self, "exact_paused_generation"):
            self.cancel_exact_paused_request(clear_visible=True)
        self.mpv_gl_resume_after_seek = False
        if hasattr(self, "mpv_gl_correct_speed_warmup_timer"):
            self.mpv_gl_correct_speed_warmup_timer.stop()
        self.mpv_gl_correct_speed_warmup_frame = None
        self.mpv_gl_correct_speed_warmup_deadline = 0.0
        self.mpv_gl_correct_speed_snapshot_deadline = 0.0
        self.mpv_gl_correct_speed_warmup_primed = False
        self.mpv_gl_correct_speed_warmup_required_frames.clear()
        renderer = self.mpv_gl_renderer
        self.mpv_gl_renderer = None
        if hasattr(self, "canvas"):
            try:
                self.canvas.release_mpv_gl_renderer(renderer)
            except Exception:
                if renderer is not None:
                    try:
                        renderer.close()
                    except Exception:
                        pass
                self.canvas.set_mpv_gl_renderer(None)
        elif renderer is not None:
            try:
                renderer.close()
            except Exception:
                pass
        self.mpv_available = False
        if self.playback_state != PlaybackState.LOADING:
            self.set_playback_state(PlaybackState.PAUSED)

    def start_mpv_gl_player(self, path: Path) -> bool:
        self.set_playback_state(PlaybackState.LOADING)
        if self.mpv_gl_renderer is not None:
            try:
                self.mpv_gl_renderer.loadfile(path)
                self.mpv_available = True
                self.canvas.set_mpv_gl_renderer(self.mpv_gl_renderer)
                self.apply_native_playback_policy()
                self.sync_player_view_to_canvas()
                self.canvas.update()
                self.set_playback_state(PlaybackState.PAUSED)
                return True
            except Exception as exc:
                self.stop_mpv_gl_player()
                QMessageBox.warning(self, "libmpv failed", f"Could not load video with libmpv:\n{exc}")
                return False
        dll_path = self.resolve_libmpv_path()
        if not dll_path:
            QMessageBox.warning(
                self,
                "libmpv not found",
                "Render=mpv_gl needs the native libmpv shared library for this platform.\n\n"
                "Set playback/libmpv_path in settings.ini or choose the library in Settings. "
                "The standalone mpv executable alone cannot provide embedded libmpv rendering.",
            )
            return False
        try:
            self.stop_decode_worker()
            self.stop_native_player()
            renderer = LibMpvOpenGLRenderer(dll_path)
            self.mpv_gl_renderer = renderer
            self.mpv_available = True
            self.canvas.set_video_dimensions(int(self.session.width or 1), int(self.session.height or 1))
            self.show_canvas_surface()
            self.canvas.prepare_mpv_gl_renderer(renderer)
            renderer.loadfile(path)
            renderer.set_speed(self.playback_speed())
            renderer.set_paused(True)
            self.apply_native_playback_policy()
            self.sync_player_view_to_canvas()
            self.canvas.update()
            self.set_playback_state(PlaybackState.PAUSED)
            return True
        except Exception as exc:
            self.stop_mpv_gl_player()
            QMessageBox.warning(self, "libmpv failed", f"Could not start mpv_gl playback:\n{exc}")
            return False

    def sync_native_overlay_geometry(self) -> None:
        if not getattr(self, "canvas_is_native_overlay", False):
            return
        host = getattr(self, "native_video_host", None)
        if host is None and self.mpv_native_window_enabled():
            host = self.ensure_native_video_host()
        if host is not None:
            self.native_video_host.show()
            self.video_stack.setCurrentWidget(self.native_video_host)
        if not self.native_playback_enabled() or not self.isVisible() or self.isMinimized():
            self.canvas.hide()
            return
        if not self.video_container.isVisible():
            self.canvas.hide()
            return
        top_left = self.video_container.mapToGlobal(QPoint(0, 0))
        size = self.video_container.size()
        if size.width() <= 0 or size.height() <= 0:
            self.canvas.hide()
            return
        self.canvas.setGeometry(top_left.x(), top_left.y(), size.width(), size.height())
        self.canvas.show()
        self.canvas.raise_()
        self.canvas.update()

    def use_canvas_as_native_overlay(self) -> None:
        if getattr(self, "canvas_is_native_overlay", False):
            self.sync_native_overlay_geometry()
            return
        if self.video_stack.indexOf(self.canvas) >= 0:
            self.video_stack.removeWidget(self.canvas)
        self.canvas.hide()
        flags = (
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.canvas.setParent(self, flags)
        self.canvas.set_native_video_mode(True)
        self.canvas_is_native_overlay = True
        self.sync_native_overlay_geometry()

    def restore_canvas_from_native_overlay(self) -> None:
        if not getattr(self, "canvas_is_native_overlay", False):
            self.canvas.set_native_video_mode(False)
            self.show_canvas_surface()
            return
        self.canvas.hide()
        self.canvas.set_native_video_mode(False)
        self.canvas.setParent(self.video_container)
        self.canvas.setWindowFlags(Qt.WindowType.Widget)
        if self.video_stack.indexOf(self.canvas) < 0:
            self.video_stack.addWidget(self.canvas)
        self.video_stack.setCurrentWidget(self.canvas)
        self.canvas_is_native_overlay = False
        self.canvas.show()
        self.canvas.raise_()
        self.canvas.update()

    def show_canvas_surface(self) -> None:
        if not hasattr(self, "canvas") or not hasattr(self, "video_stack"):
            return
        if getattr(self, "canvas_is_native_overlay", False):
            self.restore_canvas_from_native_overlay()
            return
        if self.canvas.parent() is not self.video_container:
            self.canvas.hide()
            self.canvas.setParent(self.video_container)
            self.canvas.setWindowFlags(Qt.WindowType.Widget)
        if self.video_stack.indexOf(self.canvas) < 0:
            self.video_stack.addWidget(self.canvas)
        host = getattr(self, "native_video_host", None)
        if host is not None:
            host.hide()
            host.lower()
        self.video_stack.setCurrentWidget(self.canvas)
        self.canvas.show()
        self.canvas.raise_()
        self.video_container.update()
        self.canvas.update()

    def stop_native_player(self) -> None:
        proc = self.mpv_process
        self.mpv_process = None
        self.mpv_pipe_path = ""
        self.mpv_available = False
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=1.5)
            except Exception:
                pass
            try:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=1.5)
            except Exception:
                pass
        host = getattr(self, "native_video_host", None)
        if host is not None:
            host.hide()
            host.lower()
            self.video_container.update()
        if hasattr(self, "canvas"):
            self.restore_canvas_from_native_overlay()
            if not self.mpv_native_window_enabled():
                self.show_canvas_surface()
        if not self.mpv_native_window_enabled():
            self.destroy_native_video_host()
            QApplication.processEvents()
            self.show_canvas_surface()

    def start_native_player(self, path: Path) -> bool:
        if self.mpv_gl_playback_enabled():
            return self.start_mpv_gl_player(path)
        mpv = self.resolve_mpv_executable()
        if not mpv:
            if not self.mpv_error_reported:
                self.mpv_error_reported = True
                QMessageBox.warning(self, "mpv not found", "mpv_native render mode needs mpv.exe. Set the mpv path or switch Render to cpu_frames.")
            return False
        self.stop_decode_worker()
        self.ensure_native_video_host()
        if self.mpv_process is not None and self.mpv_process.poll() is None:
            self.native_video_host.show()
            self.video_stack.setCurrentWidget(self.native_video_host)
            self.canvas.hide()
            self.native_video_host.setFocus()
            self.mpv_command(["loadfile", str(path), "replace"], tries=1)
            self.mpv_command(["set_property", "pause", True], tries=1)
            self.native_video_zoom_value, self.native_video_pan_x, self.native_video_pan_y = self.canvas_view_values_for_mpv(native_window=True)
            self._native_middle_drag = False
            self.mpv_command(["set_property", "video-zoom", float(self.native_video_zoom_value)], tries=1)
            self.mpv_command(["set_property", "video-pan-x", float(self.native_video_pan_x)], tries=1)
            self.mpv_command(["set_property", "video-pan-y", float(self.native_video_pan_y)], tries=1)
            self.apply_native_playback_policy()
            return True
        pipe_name = f"annotation_reviewer_v19_{os.getpid()}_{int(time.time() * 1000)}"
        self.mpv_pipe_path = rf"\\.\pipe\{pipe_name}"
        self.native_video_host.show()
        self.video_stack.setCurrentWidget(self.native_video_host)
        self.canvas.hide()
        self.native_video_host.setFocus()
        self.native_video_zoom_value, self.native_video_pan_x, self.native_video_pan_y = self.canvas_view_values_for_mpv(native_window=True)
        self._native_middle_drag = False
        wid = int(self.native_video_host.winId())
        cmd = [
            mpv,
            "--no-terminal",
            "--really-quiet",
            "--idle=yes",
            "--force-window=yes",
            "--keep-open=yes",
            "--pause=yes",
            "--no-osc",
            "--osd-level=0",
            "--osd-on-seek=no",
            "--cursor-autohide=always",
            "--hr-seek=yes",
            "--hr-seek-framedrop=no",
            "--demuxer-thread=yes",
            "--vd-lavc-threads=0",
            "--hwdec=auto-safe",
            f"--wid={wid}",
            f"--input-ipc-server={self.mpv_pipe_path}",
            str(path),
        ]
        try:
            self.sync_native_overlay_geometry()
            self.mpv_process = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **hidden_subprocess_kwargs())
            self.mpv_available = True
            self.mpv_error_reported = False
            self.mpv_command(["set_property", "pause", True])
            self.mpv_command(["set_property", "video-zoom", float(self.native_video_zoom_value)], tries=1)
            self.mpv_command(["set_property", "video-pan-x", float(self.native_video_pan_x)], tries=1)
            self.mpv_command(["set_property", "video-pan-y", float(self.native_video_pan_y)], tries=1)
            self.apply_native_playback_policy()
            return True
        except Exception as exc:
            self.stop_native_player()
            QMessageBox.warning(self, "mpv failed", f"Could not start mpv native playback:\n{exc}")
            return False

    def apply_render_mode(self, *, restart: bool = False) -> None:
        if not hasattr(self, "canvas"):
            return
        self.sync_reverse_playback_state()
        if self.mpv_gl_playback_enabled():
            self.stop_native_player()
            self.canvas.set_video_dimensions(int(self.session.width or 1), int(self.session.height or 1))
            self.canvas.set_native_video_mode(self.mpv_gl_renderer is not None)
            if self.mpv_gl_renderer is not None:
                self.mpv_available = True
            self.show_canvas_surface()
            if self.session.video_path is not None and (restart or self.mpv_gl_renderer is None):
                if self.start_mpv_gl_player(Path(self.session.video_path)):
                    self.schedule_mpv_gl_post_load_seek(int(self.current_frame), update_panels=False)
            return
        if self.mpv_native_window_enabled():
            self.stop_mpv_gl_player()
            self.canvas.set_video_dimensions(int(self.session.width or 1), int(self.session.height or 1))
            self.ensure_native_video_host()
            self.native_video_host.show()
            self.video_stack.setCurrentWidget(self.native_video_host)
            self.canvas.hide()
            self.native_video_host.setFocus()
            if self.session.video_path is not None and (restart or self.mpv_process is None or self.mpv_process.poll() is not None):
                if self.start_native_player(Path(self.session.video_path)):
                    self.native_seek_frame(int(self.current_frame))
        else:
            self.clear_mpv_gl_pending_seek()
            self.stop_mpv_gl_player()
            self.stop_native_player()
            self.canvas.set_native_video_mode(False)
            self.show_canvas_surface()
            if restart and self.session.video_path is not None:
                self.show_frame(int(self.current_frame), update_panels=False)

    def set_navigation_widgets_to_frame(self, frame: int) -> None:
        frame_i = self.navigation_frame(frame)
        self.current_frame = frame_i
        self.update_trajectory_window()
        if hasattr(self, 'browse_history'):
            self.browse_history.observe_frame(frame_i)
        if hasattr(self, "slider"):
            self.slider.blockSignals(True)
            self.slider.setValue(frame_i)
            self.slider.blockSignals(False)
        if hasattr(self, "frame_spin"):
            self.frame_spin.blockSignals(True)
            self.frame_spin.setValue(frame_i)
            self.frame_spin.blockSignals(False)
        if hasattr(self, "range_edit") and self.range_should_follow_frame():
            self.set_range_to_current()

    def mpv_gl_frame_from_time(self, *, nearest: bool = False) -> int | None:
        if self.mpv_gl_renderer is None:
            return None
        mpv_time = self.mpv_gl_renderer.get_double_property("time-pos")
        if not math.isfinite(mpv_time):
            return None
        return self.mpv_gl_time_to_frame(mpv_time, nearest=nearest)

    def mpv_gl_video_time_offset(self) -> float:
        """mpv rebases to the container start, our index to the first picture."""
        index = self.active_video_pts_index()
        if self.mpv_gl_renderer is None or index is None or not index.raw_pts:
            return 0.0
        first = index.raw_pts[0]
        start = self.mpv_gl_renderer.get_double_property('demuxer-start-time')
        if first is None or not math.isfinite(first) or not math.isfinite(start):
            return 0.0
        return float(first) - start

    def mpv_gl_time_to_frame(self, seconds: float, *, nearest: bool = False) -> int:
        # Allow sub-microsecond subtraction noise at an exact frame boundary.
        return self.video_pts_to_frame(
            seconds - self.mpv_gl_video_time_offset() + 1e-7, nearest=nearest)

    def mpv_gl_staged_frame(self) -> int | None:
        """Return the frame identity captured with the staged FBO pixels."""
        stage_time = safe_float(
            getattr(self.canvas, "mpv_stage_time_pos", math.nan),
            math.nan,
        )
        pts_frame = (
            self.mpv_gl_time_to_frame(stage_time, nearest=True)
            if math.isfinite(stage_time)
            else None
        )
        estimated = safe_int(
            getattr(self.canvas, "mpv_stage_estimated_frame", None),
            None,
        )
        estimated_frame = (
            int(estimated) + 1
            if estimated is not None and int(estimated) >= 0
            else None
        )
        if abs(self.mpv_gl_video_time_offset()) > 1e-7:
            # estimated-frame-number is time * FPS, not a decoded ordinal.
            # It includes the same container lead-in and is not an independent ID.
            estimated_frame = None
        if estimated_frame is not None and not (
            1 <= int(estimated_frame) <= int(self.session.max_frame)
        ):
            estimated_frame = None
        index = self.active_video_pts_index()
        if (
            pts_frame is not None
            and estimated_frame is not None
            and index is not None
            and bool(index.exact)
            and int(pts_frame) != int(estimated_frame)
        ):
            # Two independent identities disagree, so the staging render was
            # captured on a decoder boundary and must never be committed.
            return None
        return estimated_frame if estimated_frame is not None else pts_frame

    def mpv_gl_seek_tolerance(self) -> int:
        # Exact frame navigation must not accept an adjacent decoded frame as
        # success. Older settings may still contain the former tolerance of 1.
        return 0

    def handle_mpv_gl_frame_ready(self) -> None:
        if self.reverse_playback_active():
            return
        if not self.mpv_gl_playback_enabled() or not self.mpv_available or self.mpv_gl_renderer is None:
            return
        pending = self.mpv_gl_pending_frame
        if pending is not None:
            if int(self.canvas.mpv_ready_serial) > int(self.mpv_gl_pending_ready_serial):
                self.mpv_gl_pending_render_seen = True
            self.poll_mpv_gl_seek_completion()
            return
        frame_i = self.mpv_gl_frame_from_time(
            nearest=False,
        )
        if frame_i is None:
            return
        # A late render-update may arrive after a paused seek has already been
        # superseded or cancelled. It may refresh the already displayed video
        # texture, but must not advance annotation state on its own.
        if self.playback_state != PlaybackState.PLAYING:
            # A paused render-update normally comes from zoom/pan/resize. It
            # is safe to refresh only when mpv still reports the frame already
            # committed with the active overlay; otherwise retain the old FBO.
            if (
                int(frame_i) == int(self.mpv_gl_committed_frame)
                and int(frame_i) == int(getattr(self.canvas, "overlay_frame_id", -1))
            ):
                self.canvas.request_mpv_direct_render_once()
            return
        if self.playback_preserves_every_frame():
            # No-drop playback is advanced only by its explicit pending seek.
            return
        self.commit_mpv_gl_live_frame(frame_i, source="render-update")

    def commit_mpv_gl_live_frame(self, frame: int, *, source: str) -> None:
        """Pair the latest absolute mpv frame with one lightweight direct paint."""
        if self.reverse_playback_active():
            return
        frame_i = self.navigation_frame(frame)
        self.ensure_mpv_gl_correct_speed_video_surface()
        started_at = time.perf_counter()
        if (
            int(frame_i) != int(self.current_frame)
            or int(frame_i) != int(getattr(self.canvas, "overlay_frame_id", -1))
        ):
            self.canvas.set_defer_mpv_repaint(True, request_update=False)
            self.show_frame(frame_i, update_panels=False)
            self.canvas.set_defer_mpv_repaint(False, request_update=False)
        self.mpv_gl_committed_frame = int(frame_i)
        self.mpv_gl_last_live_sync_at = time.perf_counter()
        self.canvas.update()
        if self.profiler_enabled():
            elapsed_ms = max(0.0, (time.perf_counter() - started_at) * 1000.0)
            self.profiler_records.append(
                f"mpv direct commit: frame={frame_i} source={source} ui={elapsed_ms:.2f} ms"
            )

    def calibrate_mpv_gl_live_frame(self, *, force: bool = False) -> None:
        """Correct absolute overlay drift without incrementally chasing frames."""
        if (
            not self.mpv_gl_playback_enabled()
            or self.mpv_gl_renderer is None
            or self.playback_state != PlaybackState.PLAYING
            or self.playback_preserves_every_frame()
            or self.reverse_playback_active()
            or self.mpv_gl_pending_frame is not None
        ):
            return
        now = time.perf_counter()
        if not force and now - float(self.mpv_gl_last_calibration_at) < 0.20:
            return
        self.mpv_gl_last_calibration_at = now
        actual = self.mpv_gl_frame_from_time(nearest=False)
        if actual is None:
            return
        displayed = safe_int(getattr(self.canvas, "overlay_frame_id", None), self.current_frame)
        delta = int(actual) - int(displayed or self.current_frame)
        if delta == 0:
            self.mpv_gl_sync_mismatch_frame = None
            self.mpv_gl_sync_mismatch_count = 0
            self.canvas.update()
            return
        if self.mpv_gl_sync_mismatch_frame == int(actual):
            self.mpv_gl_sync_mismatch_count += 1
        else:
            self.mpv_gl_sync_mismatch_frame = int(actual)
            self.mpv_gl_sync_mismatch_count = 1
        # Correct a multi-frame error immediately. A one-frame boundary race
        # must persist for two samples before changing the overlay.
        if abs(delta) >= 2 or self.mpv_gl_sync_mismatch_count >= 2 or force:
            self.commit_mpv_gl_live_frame(int(actual), source="absolute-calibration")
            self.mpv_gl_sync_mismatch_frame = None
            self.mpv_gl_sync_mismatch_count = 0

    def request_mpv_gl_live_stage(self, frame: int) -> None:
        """Stage a playing frame without allowing a raw mpv repaint through."""
        if self.mpv_gl_renderer is None:
            return
        frame_i = self.navigation_frame(frame)
        self.mpv_gl_present_generation += 1
        token = int(self.mpv_gl_present_generation)
        self.mpv_gl_live_stage_token = token
        self.mpv_gl_live_stage_frame = frame_i
        self.canvas.request_mpv_staging_render(token, auto_promote=False)

    def handle_mpv_gl_frame_staged(self, serial: int, token: int) -> None:
        """Promote only the FBO produced for the active seek/play request."""
        del serial
        if self.reverse_playback_active():
            return
        if not self.mpv_gl_playback_enabled() or self.mpv_gl_renderer is None:
            return
        pending = self.mpv_gl_pending_frame
        if pending is not None:
            if int(token) == int(self.mpv_gl_pending_stage_token):
                self.poll_mpv_gl_seek_completion()
            return
        if self.playback_state != PlaybackState.PLAYING:
            return
        if int(token) != int(self.mpv_gl_live_stage_token):
            return
        # The staged pixels belong to the frame that requested this token.
        # Reading time-pos again here can observe the following decoded frame
        # and pair it with the wrong Overlay packet.
        frame_i = self.mpv_gl_live_stage_frame
        if frame_i is None:
            return
        if not self.commit_mpv_gl_frame(
            int(frame_i),
            update_panels=False,
            source="playback",
            staged_token=int(token),
        ):
            return
        self.mpv_gl_live_stage_frame = None

    def jump_edge(self, *, first: bool) -> None:
        frames: list[int] = []
        if self.selected_track_ids:
            for tid in self.selected_track_ids:
                frames.extend(self.session.track_frames(tid))
        if not frames:
            frames = [1, self.session.max_frame]
        self.sync_video_to_frame(min(frames) if first else max(frames), update_panels=True)

    def jump_segment_edge(self, *, first: bool) -> None:
        if self.active_track_id is None and self.active_manual_track_name:
            self.jump_manual_segment_edge(first=first)
            return
        if self.active_track_id is None:
            return
        segments = self.active_track_segments()
        index = self.segment_index_for_segments(segments)
        if index is None or not segments:
            return
        segment = segments[index]
        if first:
            if self.current_frame == int(segment["start"]) and index > 0:
                segment = segments[index - 1]
            target = int(segment["start"])
        else:
            if self.current_frame == int(segment["end"]) and index < len(segments) - 1:
                segment = segments[index + 1]
            target = int(segment["end"])
        self.sync_video_to_frame(target, update_panels=True)

    @browse_navigation(step=True)
    def step_frame(self, delta: int, *, browse: bool = True) -> None:
        if hasattr(self, "tracking_controller"):
            self.tracking_controller.navigation()
        self.pending_seek_frame = None
        self.timeline_seek_resume_intent = None
        self.mpv_gl_resume_after_seek = False
        if self.seek_preview_timer.isActive():
            self.seek_preview_timer.stop()
        if self.playback_is_running():
            self.timer.stop()
            self.stop_decode_worker()
            self.native_set_paused(True)
        elif self.native_playback_enabled():
            # Stepping is a paused operation. A delayed mpv event can leave
            # native playback running after the GUI timer has already stopped.
            self.native_set_paused(True)
        self.set_playback_state(PlaybackState.PAUSED)
        if self.mpv_gl_pending_frame is not None:
            # Do not let an almost-complete seek initiated by playback restore
            # PLAYING while this explicit manual step is being debounced.
            self.mpv_gl_pending_return_state = PlaybackState.PAUSED
            self.mpv_gl_pending_final_state = PlaybackState.PAUSED
        if self.exact_paused_pending_frame is not None:
            self.exact_paused_return_state = PlaybackState.PAUSED
        base = self.exact_paused_pending_frame if self.exact_paused_pending_frame is not None else self.current_frame
        target = max(1, min(int(base) + int(delta), self.session.max_frame))
        if (self.mpv_gl_playback_enabled() and self.mpv_available) or (
            self.session.video_path is not None and isinstance(self.cap, OrdinalVideoCapture)
        ):
            self.queue_mpv_gl_step(int(delta))
            return
        self.clear_mpv_gl_pending_seek()
        self.show_frame(target, update_panels=True)
        self.native_seek_frame(int(self.current_frame))

    def toggle_play(self) -> None:
        if hasattr(self, "tracking_controller"):
            self.tracking_controller.navigation()
        if self.playback_is_running():
            self.timer.stop()
            if hasattr(self, "mpv_gl_correct_speed_warmup_timer"):
                self.mpv_gl_correct_speed_warmup_timer.stop()
            self.mpv_gl_correct_speed_warmup_frame = None
            self.mpv_gl_correct_speed_warmup_deadline = 0.0
            self.mpv_gl_correct_speed_snapshot_deadline = 0.0
            self.mpv_gl_correct_speed_warmup_primed = False
            self.mpv_gl_correct_speed_warmup_required_frames.clear()
            self.stop_decode_worker()
            self.mpv_gl_resume_after_seek = False
            self.timeline_seek_resume_intent = None
            if self.mpv_gl_pending_frame is not None:
                self.mpv_gl_pending_return_state = PlaybackState.PAUSED
                self.mpv_gl_pending_final_state = PlaybackState.PAUSED
            if self.exact_paused_pending_frame is not None:
                self.exact_paused_return_state = PlaybackState.PAUSED
            if self.mpv_gl_playback_enabled():
                self.canvas.set_mpv_direct_render(False)
            self.native_set_paused(True)
            self.set_playback_state(PlaybackState.PAUSED)
            if (
                self.mpv_gl_pending_frame is None
                and self.exact_paused_pending_frame is None
            ):
                self.show_frame(self.current_frame, update_panels=True)
            return
        if self.exact_paused_pending_frame is not None:
            self.exact_paused_return_state = PlaybackState.PLAYING
            self.mpv_gl_resume_after_seek = (self.mpv_gl_playback_enabled()
                and not self.reverse_playback_active() and not self.playback_preserves_every_frame())
            self.sync_play_button_state()
            return
        play_from_frame = int(self.current_frame)
        if self.playback_state == PlaybackState.EOF:
            if self.reverse_playback_active() and self.current_frame <= 1:
                play_from_frame = self.session.max_frame
            elif not self.reverse_playback_active() and self.current_frame >= self.session.max_frame:
                play_from_frame = 1
        # A paused exact-frame request can still be decoding when Play is
        # pressed. Its stale completion must not restore PAUSED or keep the
        # new playback behind that obsolete request.
        if self.exact_paused_pending_frame is not None:
            self.cancel_exact_paused_request(clear_visible=False)
        if self.native_playback_enabled():
            self.clear_mpv_gl_pending_seek()
            if self.session.video_path is None:
                return
            if not self.mpv_available and not self.start_native_player(Path(self.session.video_path)):
                return
            self.native_set_speed()
            self.apply_native_playback_policy()
            self.native_set_paused(True)
        self.play_start_time = time.perf_counter()
        self.play_start_frame = play_from_frame
        self.play_last_target = play_from_frame
        self.play_next_due_time = time.perf_counter() + self.playback_interval_sec()
        if not self.native_playback_enabled():
            if self.reverse_playback_active():
                self.native_set_paused(True)
                self.canvas.set_mpv_direct_render(False)
                self.reverse_playback_warmup = True
                self.start_decode_worker(max(1, play_from_frame-1), direction=-1)
            else:
                self.start_decode_worker(play_from_frame if play_from_frame == 1 else play_from_frame + 1)
        self.update_play_timer_interval()
        self.timer.start()
        self.set_playback_state(PlaybackState.PLAYING)
        if self.mpv_gl_playback_enabled() and self.mpv_available and not self.reverse_playback_active():
            if self.playback_preserves_every_frame():
                self.canvas.set_mpv_direct_render(False)
                self.native_set_paused(True)
                if play_from_frame != int(self.current_frame):
                    self.begin_mpv_gl_seek(
                        play_from_frame,
                        update_panels=True,
                        step_seek=False,
                    )
            else:
                self.canvas.set_mpv_direct_render(True)
                try:
                    mpv_at_eof = bool(self.mpv_gl_renderer.get_flag_property("eof-reached"))
                except Exception:
                    mpv_at_eof = False
                actual_frame = self.mpv_gl_frame_from_time(nearest=True)
                visible_complete = (
                    int(play_from_frame) == int(self.current_frame)
                    and int(getattr(self.canvas, "overlay_frame_id", 0))
                    == int(self.current_frame)
                    and (
                        bool(getattr(self.canvas, "exact_paused_video_active", False))
                        or (
                            int(self.mpv_gl_committed_frame) == int(self.current_frame)
                            and int(getattr(self.canvas, "mpv_committed_serial", 0)) > 0
                        )
                    )
                )
                native_aligned = bool(
                    visible_complete
                    and not mpv_at_eof
                    and actual_frame is not None
                    and int(actual_frame) == int(play_from_frame)
                )
                if visible_complete:
                    # The complete paused video/Overlay pair is already a safe
                    # handoff surface. Do not block PLAY on another exact seek
                    # merely because libmpv's asynchronous time-pos is adjacent
                    # or an old exact decoder request is still winding down.
                    self.cancel_exact_paused_request(clear_visible=False)
                    if not native_aligned:
                        self.native_seek_frame(play_from_frame, delayed_retry=False)
                    self.mpv_gl_resume_after_seek = False
                    self.start_mpv_gl_correct_speed_warmup(play_from_frame)
                else:
                    self.mpv_gl_resume_after_seek = True
                    self.begin_mpv_gl_seek(play_from_frame, update_panels=False)
        elif self.native_playback_enabled():
            self.native_seek_frame(play_from_frame)
            self.native_set_paused(False)
        elif play_from_frame != int(self.current_frame):
            self.show_frame(play_from_frame, update_panels=True, sequential_skip=False)

    def reset_playback_clock(self, frame: int | None = None) -> None:
        if not self.playback_is_running():
            return
        frame_i = int(frame if frame is not None else self.current_frame)
        self.play_start_time = time.perf_counter()
        self.play_start_frame = frame_i
        self.play_last_target = frame_i
        self.play_next_due_time = time.perf_counter() + self.playback_interval_sec()
        if self.native_playback_enabled():
            self.native_seek_frame(frame_i)
        else:
            if self.reverse_playback_active():
                self.reverse_playback_warmup = True
                self.start_decode_worker(max(1, frame_i-1), direction=-1)
            else:
                self.start_decode_worker(frame_i + 1)

    def begin_timeline_seek(self) -> None:
        self.browse_history.begin_scrub()
        if hasattr(self, 'tracking_controller'):
            self.tracking_controller.navigation()
        # Capture this once, before the first preview seek changes PLAYING into
        # the transient SEEKING state.  Every preview and the final release use
        # the same intent, so scrubbing cannot accidentally pause playback.
        self.timeline_seek_resume_intent = self.playback_resume_intent()
        self.sync_play_button_state()

    def commit_timeline_seek(self, frame: int) -> None:
        resume = self.timeline_seek_resume_intent
        self.seek_frame(int(frame), preserve_playback=resume)
        self.timeline_seek_resume_intent = None
        self.browse_history.end_scrub(frame)
        self.sync_play_button_state()

    def queue_seek_frame(self, frame: int) -> None:
        if self.browse_history.scrub_origin is None:
            self.browse_history.begin_scrub()
        if hasattr(self, 'tracking_controller'):
            self.tracking_controller.navigation()
        self.pending_seek_frame = int(frame)
        delay_ms = max(1, safe_int(self.settings.value("playback/scrub_preview_ms", "33"), 33) or 33)
        if not self.seek_preview_timer.isActive():
            self.seek_preview_timer.start(delay_ms)

    def apply_pending_seek_frame(self) -> None:
        if self.pending_seek_frame is None:
            return
        frame = int(self.pending_seek_frame)
        self.pending_seek_frame = None
        self.seek_frame(
            frame,
            # Preview seeks stay paused while the pointer is down. The final
            # seekCommitted event restores the captured playback intent once,
            # avoiding repeated pause/resume warmups during a drag.
            preserve_playback=(
                False
                if self.timeline_seek_resume_intent is not None
                else None
            ),
        )

    @browse_navigation(step=False)
    def seek_frame(
        self,
        frame: int,
        *,
        preserve_playback: bool | None = None,
        browse: bool = True,
    ) -> None:
        lab = getattr(getattr(self, 'detection_ui', None), 'lab', None)
        if lab is not None:
            lab.navigated(frame)
        if hasattr(self, "tracking_controller"):
            self.tracking_controller.navigation()
        self.pending_seek_frame = None
        if self.seek_preview_timer.isActive():
            self.seek_preview_timer.stop()
        if not self._binding_table_selection_active:
            self._binding_navigation_refresh_frame = None
            self._binding_navigation_snapshot = None
        target = self.navigation_frame(frame)
        if self.mpv_gl_playback_enabled() and self.mpv_available:
            was_running = (
                self.playback_resume_intent()
                if preserve_playback is None
                else bool(preserve_playback)
            )
            self.mpv_gl_resume_after_seek = bool(
                was_running and not self.playback_preserves_every_frame()
            )
            if was_running:
                self.native_set_paused(True)
            # User navigation uses the coalescing exact decoder for adjacent
            # frames too.  Its sequential read path is faster than an mpv
            # absolute seek/stage cycle and cannot leave only the target UI
            # state recorded while the old video FBO remains visible.
            self.request_exact_paused_frame(
                target,
                update_panels=True,
                step_seek=False,
                source="seek",
                return_state=(
                    PlaybackState.PLAYING if was_running else PlaybackState.PAUSED
                ),
            )
            if was_running:
                self.play_start_time = time.perf_counter()
                self.play_start_frame = target
                self.play_last_target = target
                self.play_next_due_time = time.perf_counter() + self.playback_interval_sec()
            return
        self.clear_mpv_gl_pending_seek()
        self.show_frame(target, update_panels=True)
        self.native_seek_frame(target)
        self.reset_playback_clock(target)

    @browse_navigation(step=False)
    def sync_video_to_frame(self, frame: int, *, update_panels: bool = True, browse: bool = True) -> None:
        lab = getattr(getattr(self, 'detection_ui', None), 'lab', None)
        if lab is not None:
            lab.navigated(frame)
        if hasattr(self, "tracking_controller"):
            self.tracking_controller.navigation()
        target = self.navigation_frame(frame)
        if not self._binding_table_selection_active:
            self._binding_navigation_refresh_frame = None
            self._binding_navigation_snapshot = None
        if self.mpv_gl_playback_enabled() and self.mpv_available:
            was_running = self.playback_resume_intent()
            self.mpv_gl_resume_after_seek = bool(
                was_running and not self.playback_preserves_every_frame()
            )
            if was_running:
                self.native_set_paused(True)
            self.request_exact_paused_frame(
                target,
                update_panels=update_panels,
                step_seek=False,
                source="synchronized-navigation",
                return_state=(
                    PlaybackState.PLAYING if was_running else PlaybackState.PAUSED
                ),
            )
            return
        self.clear_mpv_gl_pending_seek()
        self.show_frame(target, update_panels=update_panels)
        self.native_seek_frame(target)
        self.reset_playback_clock(target)

    def playback_speed(self) -> float:
        speed = safe_float(self.speed_combo.currentText(), 1.0)
        return speed if math.isfinite(speed) and speed > 0 else 1.0

    def step_playback_speed(self, direction: int) -> None:
        choices=sorted({safe_float(self.speed_combo.itemText(i),0.) for i in range(self.speed_combo.count())})
        current=self.playback_speed()
        options=[value for value in choices if value>0 and (value>current if direction>0 else value<current)]
        if options:
            self.speed_combo.setCurrentText(f'{min(options) if direction>0 else max(options):g}')

    def toggle_playback_speed(self) -> None:
        current=self.playback_speed()
        if current!=1.:
            self._last_nonunit_speed=current
            self.speed_combo.setCurrentText('1')
        elif getattr(self,'_last_nonunit_speed',None) is not None:
            self.speed_combo.setCurrentText(f'{self._last_nonunit_speed:g}')

    def playback_interval_sec(self) -> float:
        fps = safe_float(self.session.fps, 25.0)
        if not math.isfinite(fps) or fps <= 0:
            fps = 25.0
        duration = 1.0 / fps
        index = self.active_video_pts_index()
        frame_i = max(1, min(int(self.current_frame), self.session.max_frame))
        adjacent = frame_i-1 if self.reverse_playback_active() else frame_i+1
        if index is not None and 1 <= adjacent <= index.frame_count:
            measured = abs(index.frame_to_pts(adjacent) - index.frame_to_pts(frame_i))
            if math.isfinite(measured) and measured > 0:
                duration = measured
        return max(0.001, duration / self.playback_speed())

    def playback_interval_ms(self) -> int:
        return max(1, int(round(self.playback_interval_sec() * 1000.0)))

    def update_play_timer_interval(self) -> None:
        requested = safe_int(self.settings.value("playback/display_timer_ms", "4"), 4) or 4
        self.timer.setInterval(max(1, min(16, int(requested))))

    def schedule_next_playback_tick(self, completed_at: float | None = None) -> None:
        """Advance the next presentation deadline for the active policy."""
        now = float(completed_at if completed_at is not None else time.perf_counter())
        if not self.playback_preserves_every_frame() and not self.native_playback_enabled():
            direction = -1 if self.reverse_playback_active() else 1
            adjacent = int(self.current_frame) + direction
            pts = self.frame_to_video_pts(max(1, min(self.session.max_frame, adjacent)))
            if not 1 <= adjacent <= self.session.max_frame:
                pts += direction * self.playback_interval_sec() * self.playback_speed()
            distance = direction * (pts - self.frame_to_video_pts(self.play_start_frame))
            self.play_next_due_time = max(now, float(self.play_start_time) + distance / self.playback_speed())
            return
        interval = self.playback_interval_sec()
        previous_due = float(self.play_next_due_time or now)
        # Both policies use an absolute presentation cadence. In no-drop mode
        # an expensive seek/Overlay commit therefore consumes the current
        # frame's interval instead of adding another full wait afterwards. If
        # work is slower than the selected rate, the next frame starts
        # immediately; if it is faster, the remainder is held for an even
        # cadence. Correct-speed mode may still skip to mpv's current PTS.
        self.play_next_due_time = max(previous_due + interval, now)

    def playback_speed_changed(self, text: str) -> None:
        value=safe_float(text,0.)
        if math.isfinite(value) and value>0 and value!=1.:
            self._last_nonunit_speed=value
        self.native_set_speed()
        if self.playback_is_running():
            self.play_start_time = time.perf_counter()
            self.play_start_frame = int(self.current_frame)
            self.play_last_target = int(self.current_frame)
            self.update_play_timer_interval()
            self.play_next_due_time = time.perf_counter() + self.playback_interval_sec()

    def advance_playback(self) -> None:
        if self.playback_state != PlaybackState.PLAYING:
            return
        if (
            hasattr(self, "mpv_gl_correct_speed_warmup_timer")
            and self.mpv_gl_correct_speed_warmup_timer.isActive()
        ):
            return
        self.update_play_timer_interval()
        self.ensure_mpv_gl_correct_speed_video_surface()
        self.calibrate_mpv_gl_live_frame()
        now = time.perf_counter()
        if self.play_next_due_time <= 0:
            self.play_next_due_time = now + self.playback_interval_sec()
            return
        if now < self.play_next_due_time:
            return
        realtime = not self.playback_preserves_every_frame()
        reverse = self.reverse_playback_active()
        direction = -1 if reverse else 1
        if realtime:
            elapsed = max(0.0, now - float(self.play_start_time or now))
            start_pts = self.frame_to_video_pts(int(self.play_start_frame))
            target_pts = start_pts + direction * elapsed * self.playback_speed()
            target = self.video_pts_to_frame(target_pts, nearest=False)
            if not reverse and target_pts >= self.frame_to_video_pts(self.session.max_frame) + self.playback_interval_sec() * self.playback_speed():
                target = self.session.max_frame + 1
            elif reverse and target_pts < self.frame_to_video_pts(1) - self.playback_interval_sec() * self.playback_speed():
                target = 0
            # Hold a picture until its PTS expires, including timestamp gaps.
            # Timer wakeups and rendering time must not force an extra frame.
            if ((target - int(self.current_frame)) * direction <= 0
                    and not self.native_playback_enabled()
                    and not (reverse and getattr(self, 'reverse_playback_warmup', False))):
                self.schedule_next_playback_tick(now)
                return
        else:
            target = int(self.current_frame) + direction
        if reverse and getattr(self, 'reverse_playback_warmup', False):
            # Initial decoder startup is preparation, not elapsed video time.
            # Otherwise Correct speed immediately skips the first ready block
            # and can remain behind its clock at every following boundary.
            target = int(self.decode_start_frame)
        native_playback = self.native_playback_enabled()
        if (
            native_playback
            and not self.playback_preserves_every_frame()
            and self.mpv_gl_playback_enabled()
            and self.mpv_gl_renderer is not None
        ):
            try:
                mpv_time = self.mpv_gl_renderer.get_double_property("time-pos")
                if math.isfinite(mpv_time):
                    target = self.mpv_gl_time_to_frame(mpv_time, nearest=False)
            except Exception:
                pass
        edge_reached = (not reverse and target > self.session.max_frame) or (reverse and target < 1)
        if native_playback:
            if self.mpv_gl_playback_enabled() and self.mpv_gl_renderer is not None:
                if self.playback_preserves_every_frame():
                    edge_reached = (not reverse and int(self.current_frame) >= self.session.max_frame) or (
                        reverse and int(self.current_frame) <= 1
                    )
                else:
                    eof_reached = self.mpv_gl_renderer.get_flag_property("eof-reached")
                    edge_reached = bool(eof_reached)
            else:
                # The legacy native-window backend has no property callback.
                # Keep its fallback conservative and never stop before the
                # final frame merely because it is close to the end.
                edge_reached = (not reverse and target > self.session.max_frame) or (
                    reverse and target < 1
                )
        lab = getattr(getattr(self, 'detection_ui', None), 'lab', None)
        lab_bounds = lab.loop_bounds(self.current_frame) if lab is not None else None
        lab_loop = lab_bounds is not None
        if lab_loop:
            lab_start, lab_end = lab_bounds
            edge_reached = target < lab_start or target > lab_end or (reverse and self.current_frame <= lab_start) or (not reverse and self.current_frame >= lab_end)
        if edge_reached:
            if lab_loop or (self.loop_check.isChecked() and not (lab is not None and lab.active())):
                loop_frame = (lab_end if reverse else lab_start) if lab_loop else (self.session.max_frame if reverse else 1)
                if self.cap is not None:
                    self.cap.set(cv2.CAP_PROP_POS_FRAMES, max(0, int(loop_frame) - 1))
                self.last_cap_frame = max(0, int(loop_frame) - 1)
                self.frame_cache.clear()
                self.clear_decode_queue()
                if self.mpv_gl_playback_enabled() and self.mpv_available and not reverse:
                    # Keep the last complete frame visible while libmpv seeks
                    # back to the loop boundary. The matching Overlay/HUD is
                    # committed only after mpv confirms that boundary frame.
                    if self.mpv_gl_pending_frame is not None:
                        self.clear_mpv_gl_pending_seek(
                            clear_queued=True,
                            release_repaint=False,
                        )
                    self.native_set_paused(True)
                    self.mpv_gl_resume_after_seek = not self.playback_preserves_every_frame()
                    self.begin_mpv_gl_seek(loop_frame, update_panels=False)
                elif self.native_playback_enabled():
                    self.native_seek_frame(loop_frame)
                    self.native_set_paused(False)
                elif reverse:
                    self.reverse_playback_warmup = True
                    self.start_decode_worker(loop_frame, direction=-1)
                else:
                    self.start_decode_worker(loop_frame)
                self.play_start_time = time.perf_counter()
                self.play_start_frame = loop_frame
                self.play_last_target = loop_frame
                self.play_next_due_time = time.perf_counter() + self.playback_interval_sec()
                if not (self.mpv_gl_playback_enabled() and self.mpv_available and not reverse):
                    self.show_frame(loop_frame, update_panels=False, sequential_skip=not reverse)
                return
            edge_frame = 1 if reverse else self.session.max_frame
            self.timer.stop()
            self.stop_decode_worker()
            if self.mpv_gl_playback_enabled() and self.mpv_available:
                self.mpv_gl_resume_after_seek = False
                self.native_set_paused(True)
                if (
                    int(self.current_frame) == int(edge_frame)
                    and int(getattr(self.canvas, "overlay_frame_id", 0)) == int(edge_frame)
                    and bool(getattr(self.canvas, "exact_paused_video_active", False))
                ):
                    self.play_btn.setText("▷")
                    self.clear_mpv_gl_pending_seek()
                    self.set_playback_state(PlaybackState.EOF)
                    return
                if self.mpv_gl_pending_frame is not None:
                    self.clear_mpv_gl_pending_seek(
                        clear_queued=True,
                        release_repaint=False,
                    )
                self.request_exact_paused_frame(
                    edge_frame,
                    update_panels=True,
                    step_seek=False,
                    source="playback-eof",
                    return_state=PlaybackState.EOF,
                )
                self.play_btn.setText("▷")
                return
            if self.native_playback_enabled():
                self.native_set_paused(True)
            self.play_btn.setText("▷")
            self.clear_mpv_gl_pending_seek()
            self.show_frame(edge_frame, update_panels=True, sequential_skip=False)
            self.set_playback_state(PlaybackState.EOF)
            return
        if self.native_playback_enabled():
            if self.mpv_gl_playback_enabled() and self.mpv_gl_renderer is not None:
                if self.playback_preserves_every_frame():
                    if self.exact_paused_pending_frame is not None:
                        return
                    self.request_exact_paused_frame(
                        target,
                        update_panels=False,
                        step_seek=True,
                        source="no-drop-playback",
                        return_state=PlaybackState.PLAYING,
                        sync_native=False,
                    )
                    return
                # In correct-speed mode libmpv owns the clock and
                # mpvFrameReady commits the matching Overlay/HUD.
            else:
                self.show_frame(target, update_panels=False)
            self.schedule_next_playback_tick()
            return
        allow_frame_skip = bool(realtime)
        if (reverse and realtime and getattr(self, 'reverse_playback_warmup', False)
                and hasattr(self.decode_queue, 'reverse_slots') and self.decode_queue.qsize() < 2
                and self.decode_thread is not None and self.decode_thread.is_alive()
                and not self.decode_error_message):
            # Keep one complete block ahead before starting the wall clock.
            # Short clips may finish decoding with just one block available.
            return
        if reverse:
            decoded = (self.take_decoded_frame_at_or_before(target, direction=-1) if allow_frame_skip
                       else self.take_decoded_frame(target, direction=-1))
        else:
            decoded = self.take_decoded_frame_at_or_before(target) if allow_frame_skip else self.take_decoded_frame(target)
        if decoded is None:
            thread_alive = self.decode_thread is not None and self.decode_thread.is_alive()
            if self.decode_error_message and not self.decode_error_reported:
                self.decode_error_reported = True
                error_message = self.decode_error_message
                if self.timer.isActive():
                    self.timer.stop()
                self.stop_decode_worker()
                self.play_btn.setText("▷")
                self.statusBar().showMessage(error_message)
                reply = QMessageBox.question(
                    self,
                    "Decoder failed",
                    error_message + "\n\nFallback to FFmpeg software decoding (HW none, codec auto)?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if reply == QMessageBox.StandardButton.Yes:
                    if hasattr(self, "decoder_backend_combo"):
                        self.decoder_backend_combo.setCurrentText("ffmpeg")
                    if hasattr(self, "decoder_hwaccel_combo"):
                        self.decoder_hwaccel_combo.setCurrentText("none")
                    if hasattr(self, "decoder_codec_combo"):
                        self.decoder_codec_combo.setCurrentText("auto")
                    self.start_decode_worker(int(self.current_frame), direction=direction)
                return
            restart_needed = False
            if not thread_alive:
                restart_needed = True
            elif int(getattr(self, 'decode_direction', 1)) != direction:
                restart_needed = True
            elif (int(target)-int(self.decode_start_frame))*direction < 0:
                restart_needed = True
            elif (int(self.decode_last_frame)-int(target))*direction > int(self.decode_buffer_limit):
                restart_needed = True
            elif (int(target)-int(self.decode_last_frame))*direction > max(24, int(self.decode_buffer_limit) // 2):
                # If playback has jumped far ahead, restart near the requested point.
                # Do not restart just because the worker is a few frames behind.
                restart_needed = True
            if restart_needed:
                self.start_decode_worker(target, direction=direction)
            sync_fallback = str(self.settings.value("playback/sync_read_fallback", "0")).lower() not in {"0", "false", "no"}
            if sync_fallback and (restart_needed or not thread_alive):
                seek_gap = int(target) - int(self.current_frame)
                random_seek_gap = max(1, safe_int(self.settings.value("playback/random_seek_catchup_frames", "6"), 6) or 6)
                self.show_frame(target, update_panels=False, sequential_skip=(seek_gap <= random_seek_gap))
                self.schedule_next_playback_tick()
            return
        frame_id, frame = decoded
        if reverse and getattr(self, 'reverse_playback_warmup', False):
            self.reverse_playback_warmup = False
            self.play_start_time = time.perf_counter()
            self.play_start_frame = frame_id
            self.play_last_target = frame_id
            self.play_next_due_time = self.play_start_time
        self.frame_cache[int(frame_id)] = frame
        while len(self.frame_cache) > self.frame_cache_limit:
            self.frame_cache.popitem(last=False)
        if reverse and self.mpv_gl_playback_enabled():
            self.canvas.set_mpv_direct_render(False)
            self.show_frame(frame_id, update_panels=False, frame_override=frame, force_gl_video=True)
            self.canvas.set_exact_paused_video_active(True, request_update=False)
        else:
            self.show_frame(frame_id, update_panels=False)
        self.schedule_next_playback_tick()
