from __future__ import annotations
from app.i18n import tr
from PySide6.QtCore import QTimer
from PySide6.QtCore import Slot
from pathlib import Path
from core.reviewer_core import safe_float
from core.reviewer_core import safe_int
from typing import Any
from media.video_frame_reader import OrdinalVideoCapture
import math
import numpy as np
import time
from media.mpv import PlaybackState


class Playback_SeekMixin:
    def commit_mpv_gl_frame(
        self,
        frame: int,
        *,
        update_panels: bool,
        source: str,
        mpv_wait_ms: float = 0.0,
        staged_token: int | None = None,
        presentation_epoch: int | None = None,
        seek_generation: int | None = None,
    ) -> bool:
        """Present one confirmed mpv frame only with its matching UI state."""
        frame_i = self.navigation_frame(frame)
        epoch = int(self.canvas.presentation_epoch) if presentation_epoch is None else int(presentation_epoch)
        generation = int(self.mpv_gl_seek_generation) if seek_generation is None else int(seek_generation)
        if epoch != self.canvas.presentation_epoch or generation != int(self.mpv_gl_seek_generation):
            return False
        self.canvas.set_composite_seek_generation(generation)
        if staged_token is not None:
            if not self.canvas.begin_composite_commit(
                frame_i, int(staged_token), presentation_epoch=epoch, seek_generation=generation,
            ):
                return False
            started_at = time.perf_counter()
            try:
                # show_frame writes the complete target Overlay into the
                # pending composite state. Neither half is visible yet.
                self.show_frame(frame_i, update_panels=bool(update_panels))
            except Exception:
                self.canvas.cancel_composite_commit(
                    frame_i, int(staged_token), presentation_epoch=epoch, seek_generation=generation,
                )
                raise
            if epoch != self.canvas.presentation_epoch or generation != int(self.mpv_gl_seek_generation):
                self.canvas.cancel_composite_commit(
                    frame_i, int(staged_token), presentation_epoch=epoch, seek_generation=generation,
                )
                return False
            pending_composite = getattr(self.canvas, "_pending_composite_state", None)
            if (
                self.opengl_overlay_requested()
                and (
                    pending_composite is None
                    or pending_composite.overlay_packet is None
                    or int(pending_composite.overlay_generation)
                    != int(self.overlay_packet_generation)
                )
            ):
                self.canvas.cancel_composite_commit(
                    frame_i, int(staged_token), presentation_epoch=epoch, seek_generation=generation,
                )
                return False
            if not self.canvas.commit_composite_state(
                frame_i, int(staged_token), presentation_epoch=epoch, seek_generation=generation,
            ):
                return False
        else:
            started_at = time.perf_counter()
            self.canvas.set_defer_mpv_repaint(True, request_update=False)
            try:
                self.show_frame(frame_i, update_panels=bool(update_panels))
            finally:
                if epoch == self.canvas.presentation_epoch and generation == int(self.mpv_gl_seek_generation):
                    self.canvas.set_defer_mpv_repaint(False, request_update=True)
            if epoch != self.canvas.presentation_epoch or generation != int(self.mpv_gl_seek_generation):
                return False
        self.mpv_gl_committed_frame = int(frame_i)
        if self.profiler_enabled():
            packet_wait_ms = max(0.0, (time.perf_counter() - started_at) * 1000.0)
            self.profiler_records.append(
                f"mpv atomic commit: frame={frame_i} source={source} "
                f"mpv_wait={float(mpv_wait_ms):.2f} ms "
                f"packet_ui={packet_wait_ms:.2f} ms"
            )
        return True

    def clear_mpv_gl_pending_seek(
        self,
        *,
        clear_queued: bool = True,
        release_repaint: bool = True,
    ) -> None:
        self.mpv_gl_seek_generation += 1
        self.canvas.set_composite_seek_generation(self.mpv_gl_seek_generation)
        self.exact_paused_fallback_generation = None
        self.mpv_gl_pending_frame = None
        self.mpv_gl_pending_update_panels = True
        self.mpv_gl_seek_origin_frame = None
        self.mpv_gl_seek_deadline = 0.0
        self.mpv_gl_seek_retries = 0
        self.mpv_gl_seek_frame_corrections = 0
        self.mpv_gl_seek_last_correction_at = 0.0
        self.mpv_gl_pending_is_step = False
        self.mpv_gl_pending_relative_step = False
        self.mpv_gl_pending_commit_scheduled = False
        self.mpv_gl_pending_started_at = 0.0
        self.mpv_gl_pending_ready_serial = int(getattr(self.canvas, "mpv_ready_serial", 0))
        self.mpv_gl_pending_render_seen = False
        self.mpv_gl_pending_stage_requested = False
        self.mpv_gl_pending_stage_serial = int(getattr(self.canvas, "mpv_stage_render_serial", 0))
        self.mpv_gl_pending_stage_token = 0
        self.mpv_gl_pending_final_state = None
        self.mpv_gl_pending_return_state = PlaybackState.PAUSED
        if clear_queued:
            self.mpv_gl_queued_frame = None
            self.mpv_gl_queued_update_panels = True
            if self.mpv_gl_step_timer.isActive():
                self.mpv_gl_step_timer.stop()
        if release_repaint and hasattr(self, "canvas"):
            self.canvas.set_defer_mpv_repaint(
                False,
                request_update=True,
            )
        if self.mpv_gl_seek_poll_timer.isActive():
            self.mpv_gl_seek_poll_timer.stop()

    def begin_mpv_gl_seek(
        self,
        frame: int,
        *,
        update_panels: bool = True,
        preserve_queue: bool = False,
        step_seek: bool = False,
        final_state: PlaybackState | None = None,
    ) -> None:
        frame_i = self.navigation_frame(frame)
        self.cancel_exact_paused_request(clear_visible=False)
        if hasattr(self, "canvas"):
            self.canvas.set_mpv_direct_render(False)
        # A seek issued by continuous playback must retain its original
        # PLAYING intent when a newer seek supersedes it. Explicit manual
        # stepping clears that intent in step_frame() before it can get here.
        if (
            self.playback_state in {PlaybackState.SEEKING, PlaybackState.STEPPING}
            and self.mpv_gl_pending_frame is not None
        ):
            return_state = self.mpv_gl_pending_return_state
        else:
            return_state = (
                PlaybackState.PLAYING
                if self.playback_state == PlaybackState.PLAYING
                else PlaybackState.PAUSED
            )
        self.mpv_gl_seek_generation += 1
        self.canvas.set_composite_seek_generation(self.mpv_gl_seek_generation)
        if not preserve_queue:
            self.mpv_gl_queued_frame = None
            self.mpv_gl_queued_update_panels = True
        displayed_frame = safe_int(getattr(self.canvas, "overlay_frame_id", None), None)
        self.mpv_gl_seek_origin_frame = max(
            1,
            min(
                int(displayed_frame if displayed_frame is not None else self.current_frame),
                self.session.max_frame,
            ),
        )
        self.mpv_gl_pending_frame = frame_i
        self.mpv_gl_pending_update_panels = bool(update_panels)
        self.mpv_gl_seek_retries = 0
        self.mpv_gl_seek_frame_corrections = 0
        self.mpv_gl_seek_last_correction_at = 0.0
        self.mpv_gl_pending_is_step = bool(step_seek)
        self.mpv_gl_pending_relative_step = False
        self.mpv_gl_pending_commit_scheduled = False
        self.mpv_gl_pending_started_at = time.perf_counter()
        self.mpv_gl_pending_ready_serial = int(getattr(self.canvas, "mpv_ready_serial", 0))
        self.mpv_gl_pending_render_seen = False
        self.mpv_gl_pending_stage_requested = False
        self.mpv_gl_pending_stage_serial = int(getattr(self.canvas, "mpv_stage_render_serial", 0))
        self.mpv_gl_pending_stage_token = 0
        self.mpv_gl_pending_final_state = final_state
        self.mpv_gl_pending_return_state = return_state
        self.set_playback_state(
            PlaybackState.STEPPING if step_seek else PlaybackState.SEEKING
        )
        # Exact navigation is always staged from a paused decoder. Otherwise
        # the video can advance between time-pos confirmation and paintGL.
        self.native_set_paused(True)
        if hasattr(self, "canvas"):
            self.canvas.set_defer_mpv_repaint(True, request_update=False)
        timeout_key = "playback/mpv_gl_step_wait_s" if step_seek else "playback/mpv_gl_seek_wait_s"
        timeout_default = 0.55 if step_seek else 5.0
        timeout_s = safe_float(self.settings.value(timeout_key, str(timeout_default)), timeout_default)
        if not math.isfinite(timeout_s) or timeout_s <= 0:
            timeout_s = timeout_default
        self.mpv_gl_seek_deadline = time.perf_counter() + max(0.15, float(timeout_s))
        # The poll timer owns retry policy. Scheduling six independent retry
        # timers for every wheel step caused command storms and two-frame
        # flicker when users stepped quickly.
        # Absolute PTS navigation is used for both wheel steps and goto. A
        # frame-step callback does not identify which decoded frame produced
        # it and was the remaining source of occasional one-frame errors.
        relative_step = False
        if relative_step:
            try:
                self.mpv_gl_renderer.command(
                    "frame-step"
                    if int(frame_i) > int(self.mpv_gl_seek_origin_frame)
                    else "frame-back-step"
                )
                self.mpv_gl_pending_relative_step = True
            except Exception:
                self.native_seek_frame(frame_i, delayed_retry=False)
        else:
            self.native_seek_frame(frame_i, delayed_retry=False)
        if return_state == PlaybackState.PAUSED or self.playback_preserves_every_frame():
            self.schedule_exact_paused_fallback(
                int(frame_i),
                int(self.mpv_gl_seek_generation),
            )
        if not self.mpv_gl_seek_poll_timer.isActive():
            self.mpv_gl_seek_poll_timer.start()

    def schedule_mpv_gl_post_load_seek(self, frame: int, *, update_panels: bool = False) -> None:
        frame_i = self.navigation_frame(frame)
        epoch = int(self.canvas.presentation_epoch)
        generation = int(self.mpv_gl_seek_generation)

        def run_seek() -> None:
            if epoch != self.canvas.presentation_epoch or generation != int(self.mpv_gl_seek_generation):
                return
            if not self.mpv_gl_playback_enabled() or not self.mpv_available or self.mpv_gl_renderer is None:
                return
            if self.reverse_playback_active():
                self.request_exact_paused_frame(frame_i, update_panels=update_panels,
                    step_seek=False, source='reverse-post-load', sync_native=False)
                return
            pending = self.mpv_gl_pending_frame
            if pending is not None:
                return
            if int(self.current_frame) != frame_i:
                return
            actual = self.mpv_gl_frame_from_time(nearest=True)
            if (
                actual is not None
                and abs(int(actual) - int(frame_i)) <= self.mpv_gl_seek_tolerance()
                and int(getattr(self.canvas, "overlay_frame_id", 0)) == int(frame_i)
                and int(getattr(self.canvas, "mpv_committed_serial", 0)) > 0
            ):
                # A previous post-load retry already completed. Do not let the
                # remaining delayed timers restart the same seek.
                self.mpv_gl_committed_frame = int(frame_i)
                if not bool(getattr(self.canvas, "defer_mpv_repaint", False)):
                    self.canvas.update()
                return
            self.begin_mpv_gl_seek(frame_i, update_panels=update_panels)

        QTimer.singleShot(0, run_seek)

    def poll_mpv_gl_seek_completion(self) -> None:
        frame_i = self.mpv_gl_pending_frame
        if frame_i is None:
            self.mpv_gl_seek_poll_timer.stop()
            return
        if not self.mpv_gl_playback_enabled() or not self.mpv_available or self.mpv_gl_renderer is None:
            self.clear_mpv_gl_pending_seek()
            return
        actual = self.mpv_gl_frame_from_time(nearest=True)
        if int(getattr(self.canvas, "mpv_ready_serial", 0)) > int(self.mpv_gl_pending_ready_serial):
            self.mpv_gl_pending_render_seen = True
        relative_step = bool(self.mpv_gl_pending_relative_step)
        target_ready = bool(self.mpv_gl_pending_render_seen) and (
            actual is not None
            and abs(int(actual) - int(frame_i)) <= self.mpv_gl_seek_tolerance()
        )
        if target_ready and not self.mpv_gl_pending_stage_requested:
            # render-update only announces that libmpv wants a repaint. Stage
            # it first, then wait for paintGL to confirm a finished FBO.
            self.mpv_gl_present_generation += 1
            token = int(self.mpv_gl_present_generation)
            self.mpv_gl_pending_stage_requested = True
            self.mpv_gl_pending_stage_token = token
            self.mpv_gl_pending_stage_serial = int(
                getattr(self.canvas, "mpv_stage_render_serial", 0)
            )
            self.canvas.request_mpv_staging_render(token, auto_promote=False)
            return
        stage_complete = (
            target_ready
            and bool(self.mpv_gl_pending_stage_requested)
            and int(getattr(self.canvas, "mpv_stage_render_serial", 0))
            > int(self.mpv_gl_pending_stage_serial)
            and int(getattr(self.canvas, "mpv_stage_render_token", -1))
            == int(self.mpv_gl_pending_stage_token)
        )
        staged_frame = self.mpv_gl_staged_frame() if stage_complete else None
        ready = bool(stage_complete and staged_frame == int(frame_i))
        if stage_complete and not ready:
            # The render callback and time-pos observation referred to the
            # target, but the FBO itself captured another decoder state. Drop
            # it and request a fresh exact seek; never publish target Overlay
            # over those pixels.
            self.mpv_gl_pending_stage_requested = False
            self.mpv_gl_pending_stage_serial = int(
                getattr(self.canvas, "mpv_stage_render_serial", 0)
            )
            self.mpv_gl_pending_stage_token = 0
            self.mpv_gl_pending_ready_serial = int(
                getattr(self.canvas, "mpv_ready_serial", 0)
            )
            self.mpv_gl_pending_render_seen = False
            self.mpv_gl_pending_relative_step = False
            self.native_seek_frame(int(frame_i), delayed_retry=False)
            self.mpv_gl_seek_retries += 1
            self.mpv_gl_seek_deadline = time.perf_counter() + 0.45
            return
        expired = self.mpv_gl_seek_deadline > 0 and time.perf_counter() >= self.mpv_gl_seek_deadline
        if ready:
            self.finish_mpv_gl_pending_seek(int(frame_i))
            return
        elapsed = (
            max(0.0, time.perf_counter() - float(self.mpv_gl_pending_started_at))
            if self.mpv_gl_pending_started_at > 0
            else 0.0
        )
        if (
            not relative_step
            and
            actual is not None
            and abs(int(actual) - int(frame_i)) == 1
            and self.mpv_gl_seek_frame_corrections < 2
            and elapsed >= 0.08
            and (
                self.mpv_gl_seek_last_correction_at <= 0
                or time.perf_counter() - self.mpv_gl_seek_last_correction_at >= 0.08
            )
        ):
            # Some files expose an exact-seek boundary where libmpv repeatedly
            # resolves the requested timestamp to the adjacent frame. A single
            # decoded-frame correction is more reliable than submitting the
            # same absolute timestamp again.
            try:
                command = (
                    "frame-step"
                    if int(actual) < int(frame_i)
                    else "frame-back-step"
                )
                self.mpv_gl_pending_relative_step = True
                self.mpv_gl_pending_ready_serial = int(
                    getattr(self.canvas, "mpv_ready_serial", 0)
                )
                self.mpv_gl_pending_render_seen = False
                self.mpv_gl_pending_stage_requested = False
                self.mpv_gl_pending_stage_serial = int(
                    getattr(self.canvas, "mpv_stage_render_serial", 0)
                )
                self.mpv_gl_pending_stage_token = 0
                self.mpv_gl_renderer.command(command)
                self.mpv_gl_seek_frame_corrections += 1
                self.mpv_gl_seek_last_correction_at = time.perf_counter()
                self.mpv_gl_seek_deadline = time.perf_counter() + 0.25
                return
            except Exception:
                pass
        if not expired:
            return
        step_seek = bool(self.mpv_gl_pending_is_step)
        if relative_step:
            # Reissuing frame-step after an uncertain callback would advance
            # another frame. Retain the complete frame instead of skipping.
            self.abort_mpv_gl_pending_seek(
                actual_frame=actual,
                message=f"mpv_gl step did not render frame {frame_i}",
            )
            return
        retry_key = "playback/mpv_gl_step_retry_count" if step_seek else "playback/mpv_gl_seek_retry_count"
        retry_default = 1
        max_retries = max(0, safe_int(self.settings.value(retry_key, str(retry_default)), retry_default) or 0)
        if self.mpv_gl_seek_retries < max_retries:
            self.mpv_gl_seek_retries += 1
            retry_wait_key = "playback/mpv_gl_step_retry_wait_s" if step_seek else "playback/mpv_gl_seek_retry_wait_s"
            retry_wait_default = 0.15 if step_seek else 0.45
            retry_wait = safe_float(
                self.settings.value(retry_wait_key, str(retry_wait_default)),
                retry_wait_default,
            )
            if not math.isfinite(retry_wait) or retry_wait <= 0:
                retry_wait = retry_wait_default
            self.mpv_gl_seek_deadline = time.perf_counter() + max(0.08, float(retry_wait))
            self.mpv_gl_pending_ready_serial = int(
                getattr(self.canvas, "mpv_ready_serial", 0)
            )
            self.mpv_gl_pending_render_seen = False
            self.mpv_gl_pending_stage_requested = False
            self.mpv_gl_pending_stage_serial = int(
                getattr(self.canvas, "mpv_stage_render_serial", 0)
            )
            self.mpv_gl_pending_stage_token = 0
            self.native_seek_frame(frame_i, delayed_retry=False)
            return
        self.abort_mpv_gl_pending_seek(
            actual_frame=actual,
            message=f"mpv_gl seek did not confirm frame {frame_i}",
        )

    def abort_mpv_gl_pending_seek(
        self,
        *,
        actual_frame: int | None = None,
        message: str = "mpv_gl seek did not complete",
    ) -> None:
        pending = self.mpv_gl_pending_frame
        if pending is None:
            return
        origin = self.mpv_gl_seek_origin_frame
        update_panels = bool(self.mpv_gl_pending_update_panels)
        return_state = self.mpv_gl_pending_return_state
        # Exact paused navigation must never present an adjacent decoded frame
        # as if it were the requested target. Retain the last complete frame.
        fallback = safe_int(origin, None)
        if fallback is None:
            fallback = safe_int(getattr(self.canvas, "overlay_frame_id", None), None)
        if fallback is None:
            fallback = safe_int(actual_frame, self.current_frame)
        fallback = max(1, min(int(fallback or 1), self.session.max_frame))
        self.clear_mpv_gl_pending_seek(clear_queued=True, release_repaint=False)
        self.commit_mpv_gl_frame(
            fallback,
            update_panels=update_panels,
            source="seek-timeout",
        )
        self.statusBar().showMessage(
            tr('{v0}; retained complete frame {v1}.', v0=(message), v1=(fallback)),
            6000,
        )
        self.set_playback_state(PlaybackState.PAUSED)
        if return_state == PlaybackState.PLAYING and self.mpv_gl_resume_after_seek:
            self.resume_mpv_playback_after_seek()
        elif return_state == PlaybackState.PLAYING:
            # No-frame-drop mode cannot safely skip a failed exact step.
            self.timer.stop()
            self.stop_decode_worker()
            self.native_set_paused(True)
            self.play_btn.setText(tr("▷"))

    def resume_mpv_playback_after_seek(self) -> None:
        if not self.mpv_gl_resume_after_seek:
            return
        self.mpv_gl_resume_after_seek = False
        if self.playback_preserves_every_frame():
            return
        self.start_mpv_gl_correct_speed_warmup(int(self.current_frame))

    def current_correct_speed_prime_key(self) -> tuple[Any, ...]:
        video_path = self.session.video_path
        video_identity: tuple[Any, ...]
        if video_path is not None and Path(video_path).exists():
            stat = Path(video_path).stat()
            video_identity = (
                str(Path(video_path).resolve()),
                int(stat.st_size),
                int(stat.st_mtime_ns),
            )
        else:
            video_identity = (str(video_path or ""), 0, 0)
        style = self.current_overlay_style(playing=True)
        trail_config = self.current_trail_render_config()
        return (
            video_identity,
            int(self._annotation_revision),
            int(self.overlay_packet_generation),
            int(self.overlay_data_store.snapshot_revision()),
            style.cache_key(),
            trail_config.cache_key(),
            self.camera_interpolator_signature()
            if self.camera_motion_keyframes
            else (),
        )

    def correct_speed_prime_count(self, frame: int, limit: int) -> int:
        """Size the initial packet window from current Overlay complexity."""
        if limit <= 0:
            return 0
        packet = getattr(self.canvas, "gl_overlay_packet", None)
        if packet is None or int(packet.frame_id) != int(frame):
            return min(limit, 4)
        complexity = (
            int(packet.rects.shape[0])
            + int(packet.manual_points.shape[0])
            + len(packet.text)
            + int(packet.trail_segments.shape[0]) // 64
        )
        return min(limit, max(3, min(12, 3 + int(math.ceil(complexity / 120.0)))))

    def start_mpv_gl_correct_speed_warmup(self, frame: int) -> None:
        """Prime retained Overlay packets before releasing libmpv's clock."""
        frame_i = self.navigation_frame(frame)
        if (
            not self.mpv_gl_playback_enabled()
            or self.mpv_gl_renderer is None
            or self.playback_preserves_every_frame()
            or self.reverse_playback_active()
        ):
            return
        self.native_set_paused(True)
        self.canvas.set_mpv_direct_render(False)
        self.mpv_gl_correct_speed_warmup_frame = frame_i
        self.mpv_gl_correct_speed_warmup_primed = False
        self.mpv_gl_correct_speed_warmup_draw_serial = int(
            getattr(self.canvas, "gl_overlay_draw_serial", 0)
        )
        self.mpv_gl_correct_speed_warmup_generation = 0
        self.mpv_gl_correct_speed_warmup_required_frames.clear()
        prime_key = self.current_correct_speed_prime_key()
        generation_is_primed = self.mpv_gl_correct_speed_prime_key == prime_key
        timeout_ms = safe_int(
            self.settings.value("playback/mpv_gl_start_warmup_ms", "750"),
            750,
        )
        timeout_ms = max(0, min(3000, int(timeout_ms or 0)))
        self.mpv_gl_correct_speed_packet_wait_s = float(timeout_ms) / 1000.0
        self.mpv_gl_correct_speed_warmup_deadline = (
            time.perf_counter() + self.mpv_gl_correct_speed_packet_wait_s
        )
        # Playback readiness is bounded by the current packet window. Full
        # retained indexes may continue compiling in the background; waiting
        # for a long video's complete snapshot here made a small Edit delay
        # every subsequent PLAY by many seconds.
        self.mpv_gl_correct_speed_snapshot_deadline = 0.0
        # Build packets with the actual playing style (for example whether ID
        # text is visible while playing), while libmpv itself remains paused.
        # Otherwise changing PAUSED -> PLAYING invalidates the packets that
        # this warmup just prepared.
        self.set_playback_state(PlaybackState.PLAYING)
        self.show_frame(frame_i, update_panels=False)
        # Keep both the GUI playback timer and libmpv paused until the actual
        # packet/draw readiness checks below pass. A stale session-level flag
        # is not sufficient after Edit/Match/Camera/style revisions.
        if self.timer.isActive():
            self.timer.stop()
        self.mpv_gl_correct_speed_session_primed = bool(generation_is_primed)
        self.play_btn.setText(tr("||"))
        if timeout_ms <= 0:
            self.finish_mpv_gl_correct_speed_warmup()
        else:
            self.mpv_gl_correct_speed_warmup_timer.start(10)

    def finish_mpv_gl_correct_speed_warmup(self) -> None:
        frame = self.mpv_gl_correct_speed_warmup_frame
        if (
            frame is None
            or self.playback_state != PlaybackState.PLAYING
            or not self.mpv_gl_playback_enabled()
            or self.mpv_gl_renderer is None
            or self.playback_preserves_every_frame()
        ):
            self.mpv_gl_correct_speed_warmup_frame = None
            self.mpv_gl_correct_speed_warmup_deadline = 0.0
            self.mpv_gl_correct_speed_snapshot_deadline = 0.0
            self.mpv_gl_correct_speed_warmup_primed = False
            self.mpv_gl_correct_speed_warmup_required_frames.clear()
            return
        if self.mpv_gl_pending_frame is not None:
            visible_complete = bool(
                int(self.mpv_gl_pending_frame) == int(frame)
                and int(getattr(self.canvas, "overlay_frame_id", -1)) == int(frame)
                and int(getattr(self.canvas, "mpv_committed_serial", 0)) > 0
            )
            if visible_complete:
                # Playback does not need to keep waiting for a stale paused
                # frame-step correction when this complete frame is already
                # visible. Let libmpv align in the background during warmup.
                self.clear_mpv_gl_pending_seek(
                    clear_queued=True,
                    release_repaint=False,
                )
                self.mpv_gl_resume_after_seek = False
                self.native_seek_frame(int(frame), delayed_retry=False)
            else:
                # The seek completion path resumes warmup for the committed frame.
                # Do not release mpv's clock, but do not abandon PLAYING either.
                self.mpv_gl_resume_after_seek = True
                self.mpv_gl_correct_speed_warmup_timer.start(10)
                return
        now = time.perf_counter()
        before_deadline = now < float(self.mpv_gl_correct_speed_warmup_deadline)
        if not self.mpv_gl_correct_speed_warmup_primed:
            # show_frame() has already built the current JIT/retained packet
            # and queued this bounded future window. Do not wait for a full
            # dataframe snapshot before allowing libmpv's clock to run.
            self.mpv_gl_correct_speed_warmup_generation = int(
                self.overlay_packet_generation
            )
            prefetch_count = max(
                0,
                int(self.overlay_packet_prefetch_frames_spin.value())
                if hasattr(self, "overlay_packet_prefetch_frames_spin")
                else 0,
            )
            prime_count = self.correct_speed_prime_count(
                int(frame),
                prefetch_count,
            )
            last_required = min(int(self.session.max_frame), int(frame) + prime_count)
            self.mpv_gl_correct_speed_warmup_required_frames = set(
                range(int(frame) + 1, last_required + 1)
            )
            self.mpv_gl_correct_speed_warmup_primed = True
            # Force a paint request even when show_frame reused the same
            # retained packet. The warmup is complete only after render_gl_overlay
            # confirms this frame was actually submitted once.
            self.canvas.update()
        if (before_deadline and self.opengl_overlay_requested() and self.canvas.gl_overlay_enabled
                and self.canvas.isVisible() and self.canvas.isValid()):
            draw_ready = (
                self.canvas.gl_overlay_draw_serial > self.mpv_gl_correct_speed_warmup_draw_serial
                and self.canvas.gl_overlay_last_drawn_frame == int(frame)
            )
            completed_frames, generation_pending = self.overlay_scheduler.generation_progress(
                int(self.mpv_gl_correct_speed_warmup_generation)
            )
            prefetch_ready = self.mpv_gl_correct_speed_warmup_required_frames.issubset(completed_frames)
            if not draw_ready or (not prefetch_ready and generation_pending > 0):
                self.mpv_gl_correct_speed_warmup_timer.start(10)
                return
        self.mpv_gl_correct_speed_warmup_frame = None
        self.mpv_gl_correct_speed_warmup_deadline = 0.0
        self.mpv_gl_correct_speed_snapshot_deadline = 0.0
        self.mpv_gl_correct_speed_warmup_primed = False
        self.mpv_gl_correct_speed_warmup_required_frames.clear()
        self.mpv_gl_correct_speed_session_primed = True
        self.mpv_gl_resources_primed = True
        self.mpv_gl_correct_speed_prime_key = self.current_correct_speed_prime_key()
        self.play_start_time = time.perf_counter()
        self.play_start_frame = int(frame)
        self.play_last_target = int(frame)
        self.play_next_due_time = time.perf_counter() + self.playback_interval_sec()
        self.canvas.set_exact_paused_video_active(False, request_update=False)
        self.canvas.set_mpv_direct_render(True)
        self.update_play_timer_interval()
        if not self.timer.isActive():
            self.timer.start()
        self.native_set_paused(False)
        self.statusBar().showMessage(tr("Playback started."), 1500)

    def finish_mpv_gl_pending_seek(self, display_frame: int | None = None) -> None:
        pending = self.mpv_gl_pending_frame
        if pending is None:
            return
        refresh_binding_sidebars = (
            self._binding_navigation_refresh_frame is not None
            and int(self._binding_navigation_refresh_frame) == int(pending)
        )
        frame_i = max(1, min(int(display_frame if display_frame is not None else pending), self.session.max_frame))
        update_panels = bool(self.mpv_gl_pending_update_panels)
        wait_started_at = float(self.mpv_gl_pending_started_at or 0.0)
        queued = self.mpv_gl_queued_frame
        queued_update_panels = bool(self.mpv_gl_queued_update_panels)
        requested_final_state = self.mpv_gl_pending_final_state
        return_state = self.mpv_gl_pending_return_state
        staged_token = int(self.mpv_gl_pending_stage_token)
        self.exact_paused_fallback_generation = None
        self.clear_mpv_gl_pending_seek(
            clear_queued=False,
            release_repaint=False,
        )
        if queued is not None and int(queued) != int(pending):
            # A newer seek supersedes this staged frame. Never promote the old
            # FBO: doing so publishes old video pixels while the UI is already
            # preparing the newer Overlay generation.
            if self.mpv_gl_step_timer.isActive():
                self.mpv_gl_step_timer.stop()
            self.mpv_gl_queued_frame = None
            self.mpv_gl_queued_update_panels = True
            self.begin_mpv_gl_seek(int(queued), update_panels=queued_update_panels, step_seek=True)
            return
        self.mpv_gl_queued_frame = None
        self.mpv_gl_queued_update_panels = True
        mpv_wait_ms = (
            max(0.0, (time.perf_counter() - wait_started_at) * 1000.0)
            if wait_started_at > 0
            else 0.0
        )
        committed = self.commit_mpv_gl_frame(
            frame_i,
            update_panels=update_panels,
            source="seek",
            mpv_wait_ms=mpv_wait_ms,
            staged_token=staged_token or None,
        )
        if not committed:
            # The target video surface was not ready after all. Keep the last
            # complete frame and issue one fresh exact seek rather than
            # publishing the target Overlay on stale video pixels.
            self.begin_mpv_gl_seek(
                int(frame_i),
                update_panels=update_panels,
                step_seek=True,
            )
            return
        self.set_playback_state(
            requested_final_state
            or return_state
        )
        if refresh_binding_sidebars:
            self._binding_navigation_refresh_frame = None
            snapshot = self._binding_navigation_snapshot
            self.refresh_sidebars_after_binding_navigation(snapshot)
            self._binding_navigation_snapshot = None
        if self.playback_state == PlaybackState.PLAYING and self.playback_preserves_every_frame():
            self.schedule_next_playback_tick()
        self.resume_mpv_playback_after_seek()

    def queue_native_seek_retries(self, frame: int) -> None:
        frame_i = int(frame)
        generation = int(self.mpv_gl_seek_generation)
        epoch = int(self.canvas.presentation_epoch)

        def retry() -> None:
            if epoch != self.canvas.presentation_epoch or generation != int(self.mpv_gl_seek_generation):
                return
            pending = self.mpv_gl_pending_frame
            if pending is not None and int(pending) != frame_i:
                return
            if pending is None and int(self.current_frame) != frame_i:
                return
            if not self.native_playback_enabled() or not self.mpv_available:
                return
            self.native_seek_frame(frame_i, delayed_retry=False)

        QTimer.singleShot(180, retry)

    def queue_mpv_gl_step(self, delta: int) -> None:
        preview = getattr(self, 'seek_thumbnail', None)
        if preview is not None:
            preview.worker.allow_background(False)
        base = self.mpv_gl_queued_frame
        if base is None:
            base = self.exact_paused_pending_frame
        if base is None:
            base = self.mpv_gl_pending_frame
        if base is None:
            base = int(self.current_frame)
        target = max(1, min(int(base) + int(delta), self.session.max_frame))
        if self.mpv_gl_pending_frame is not None:
            self.clear_mpv_gl_pending_seek(clear_queued=False, release_repaint=False)
        self.mpv_gl_queued_frame = int(target)
        self._queued_step_size = max(1, abs(int(delta)))
        self.mpv_gl_queued_update_panels = True
        # Collect single steps within this event loop turn. Keep the wheel
        # throttle for larger jumps without delaying every frame by 12 ms.
        if not self.mpv_gl_step_timer.isActive():
            self.mpv_gl_step_timer.start(0 if self._queued_step_size == 1 else 12)

    def flush_mpv_gl_step(self) -> None:
        target = self.mpv_gl_queued_frame
        if target is None:
            return
        # Only one exact step may be in flight. Replacing it on each key repeat
        # invalidates every completed picture when decoding takes longer than
        # the repeat interval. Accumulate the destination while it finishes.
        if self.exact_paused_pending_frame is not None and self._exact_step_in_flight:
            return
        # Drain short bursts in order. Keep long scrubs bounded by coalescing
        # positions outside the nearby-frame window.
        remaining = None
        distance = int(target) - int(self.current_frame)
        stride = self._queued_step_size
        if stride < abs(distance) <= 12:
            remaining = target
            target = int(self.current_frame) + (stride if distance > 0 else -stride)
        update_panels = bool(self.mpv_gl_queued_update_panels)
        self.mpv_gl_queued_frame = None
        self.mpv_gl_queued_update_panels = True
        # Supersede an unconfirmed intermediate seek instead of waiting for
        # its timeout and retry cycle.
        if self.mpv_gl_pending_frame is not None:
            self.clear_mpv_gl_pending_seek(
                clear_queued=False,
                release_repaint=False,
            )
        self.request_exact_paused_frame(
            int(target),
            update_panels=update_panels,
            step_seek=True,
            source="coalesced-step",
            return_state=PlaybackState.PAUSED,
            # The exact decoded image owns the paused surface. Align libmpv
            # once when playback resumes, rather than run two simultaneous
            # seeking decoders for every wheel packet.
            sync_native=False,
        )
        self.mpv_gl_queued_frame = remaining

    def exact_paused_seek_threshold(self) -> int:
        value = safe_int(
            self.settings.value("playback/exact_paused_large_seek_frames", "3"),
            3,
        )
        return max(1, min(30, int(value or 3)))

    def should_use_exact_paused_decode(self, target: int) -> bool:
        displayed = safe_int(getattr(self.canvas, "overlay_frame_id", None), None)
        origin = int(displayed if displayed is not None else self.current_frame)
        return abs(int(target) - origin) > self.exact_paused_seek_threshold()

    def cancel_exact_paused_request(self, *, clear_visible: bool = False) -> None:
        if self.exact_paused_pending_frame is not None:
            self.exact_paused_decoder.cancel()
        self.exact_paused_generation += 1
        self.exact_paused_pending_frame = None
        self.exact_paused_fallback_generation = None
        if clear_visible and hasattr(self, "canvas"):
            self.canvas.set_exact_paused_video_active(False, request_update=False)

    def request_exact_paused_frame(
        self,
        frame: int,
        *,
        update_panels: bool,
        step_seek: bool,
        source: str,
        return_state: PlaybackState | None = None,
        sync_native: bool = True,
    ) -> None:
        video_path = self.session.video_path
        if video_path is None:
            return
        frame_i = self.navigation_frame(frame)
        if source != 'nearby-picture':
            self._nearby_picture_origin = frame_i
            self._nearby_picture_failed = set()
        if return_state is None:
            return_state = (
                PlaybackState.PLAYING
                if self.playback_state == PlaybackState.PLAYING
                else PlaybackState.PAUSED
            )
        if self.exact_paused_pending_frame == frame_i:
            self.exact_paused_update_panels |= bool(update_panels)
            self.exact_paused_return_state = return_state
            return
        self.clear_mpv_gl_pending_seek(
            clear_queued=True,
            release_repaint=False,
        )
        self.exact_paused_generation += 1
        generation = int(self.exact_paused_generation)
        self.exact_paused_pending_frame = int(frame_i)
        self._exact_step_in_flight = source == "coalesced-step"
        self.exact_paused_update_panels = bool(update_panels)
        self.exact_paused_return_state = return_state
        self.exact_paused_fallback_generation = None
        sequential_playback = bool(
            not sync_native and return_state == PlaybackState.PLAYING
        )
        if not sequential_playback:
            self.set_playback_state(
                PlaybackState.STEPPING if step_seek else PlaybackState.SEEKING
            )
        if sync_native:
            self.native_set_paused(True)
        self.canvas.set_mpv_direct_render(False)
        # Keep libmpv close to the exact decoded frame for a cheap handoff when
        # playback resumes. Its asynchronous render updates cannot publish
        # while the exact transaction is pending.
        if sync_native:
            self.native_seek_frame(frame_i, delayed_retry=False)
        self.exact_paused_decoder.request(generation, video_path, frame_i)
        timeout_ms = max(
            250,
            min(
                5000,
                safe_int(
                    self.settings.value("playback/exact_paused_decode_timeout_ms", "1500"),
                    1500,
                )
                or 1500,
            ),
        )

        def exact_timeout() -> None:
            if (
                int(generation) != int(self.exact_paused_generation)
                or self.exact_paused_pending_frame is None
                or int(self.exact_paused_pending_frame) != int(frame_i)
            ):
                return
            if isinstance(self.cap, OrdinalVideoCapture):
                # A first ordinal index can take longer than a normal seek.
                # Keep the last verified picture visible; an FPS/PTS fallback
                # would silently relabel a different picture after a PTS gap.
                self.statusBar().showMessage(tr('Locating decoded picture {v0}; waiting for the frame index/decoder...', v0=(frame_i)),5000)
                return
            pending_return = self.exact_paused_return_state
            pending_update_panels = bool(self.exact_paused_update_panels)
            self.cancel_exact_paused_request(clear_visible=False)
            self.set_playback_state(pending_return)
            if not sync_native and pending_return == PlaybackState.PLAYING:
                # No-frame-drop playback uses the sequential decoder as its
                # authoritative source. Do not fall back to an mpv step that
                # can block the whole playback state on one unconfirmed frame.
                self.statusBar().showMessage(
                    tr('Exact frame decode timed out at frame {v0}; retrying sequential decode.', v0=(frame_i)),
                    3000,
                )
                self.play_next_due_time = time.perf_counter()
                if not self.timer.isActive():
                    self.timer.start()
                return
            self.begin_mpv_gl_seek(
                int(frame_i),
                update_panels=pending_update_panels,
                step_seek=bool(step_seek),
                final_state=pending_return,
            )

        QTimer.singleShot(int(timeout_ms), exact_timeout)
        if self.profiler_enabled():
            self.profiler_records.append(
                f"exact paused request: frame={frame_i} source={source} generation={generation}"
            )

    def schedule_exact_paused_fallback(self, frame: int, seek_generation: int) -> None:
        epoch = int(self.canvas.presentation_epoch)
        wait_ms = safe_int(
            self.settings.value("playback/exact_paused_step_fallback_ms", "90"),
            90,
        )
        wait_ms = max(30, min(500, int(wait_ms or 90)))
        self.exact_paused_fallback_generation = int(seek_generation)

        def fallback() -> None:
            if epoch != self.canvas.presentation_epoch:
                return
            if self.exact_paused_fallback_generation != int(seek_generation):
                return
            if int(self.mpv_gl_seek_generation) != int(seek_generation):
                return
            pending = self.mpv_gl_pending_frame
            if pending is None or int(pending) != int(frame):
                return
            update_panels = bool(self.mpv_gl_pending_update_panels)
            return_state = self.mpv_gl_pending_return_state
            step_seek = bool(self.mpv_gl_pending_is_step)
            self.request_exact_paused_frame(
                int(frame),
                update_panels=update_panels,
                step_seek=step_seek,
                source="mpv-step-timeout",
                return_state=return_state,
            )

        QTimer.singleShot(wait_ms, fallback)

    @Slot(int, int, object, str)
    def handle_exact_paused_frame_ready(
        self,
        generation: int,
        frame_id: int,
        frame: object,
        error: str,
    ) -> None:
        if (
            int(generation) != int(self.exact_paused_generation)
            or self.exact_paused_pending_frame is None
            or int(frame_id) != int(self.exact_paused_pending_frame)
        ):
            return
        update_panels = bool(self.exact_paused_update_panels)
        return_state = self.exact_paused_return_state
        resuming_seek = self.playback_state in (PlaybackState.SEEKING, PlaybackState.STEPPING) or (
            frame_id == self.play_start_frame and self.decode_stop.is_set())
        self.exact_paused_pending_frame = None
        if self._exact_step_in_flight and self.mpv_gl_queued_frame is not None:
            self.mpv_gl_step_timer.start(0)
        if error or frame is None:
            if isinstance(self.cap, OrdinalVideoCapture):
                if return_state != PlaybackState.PLAYING and getattr(self.session, 'video_frame_count_verified', False):
                    failed = getattr(self, '_nearby_picture_failed', set())
                    failed.add(int(frame_id))
                    self._nearby_picture_failed = failed
                    origin = getattr(self, '_nearby_picture_origin', int(frame_id))
                    candidates = [origin + delta for distance in range(1, 9) for delta in (-distance, distance)]
                    nearby = next((f for f in candidates if 1 <= f <= self.session.max_frame and f not in failed), None)
                    if nearby is not None:
                        self.request_exact_paused_frame(nearby, update_panels=update_panels, step_seek=False,
                            source='nearby-picture', return_state=PlaybackState.PAUSED)
                        return
                self.set_playback_state(PlaybackState.PAUSED)
                self.statusBar().showMessage(tr('Could not verify decoded picture {v0}: {v1}. The last verified picture is retained.', v0=(frame_id), v1=(error or 'end of stream')),8000)
                self.set_navigation_widgets_to_frame(self.current_frame)
                return
            if (
                return_state == PlaybackState.PLAYING
                and self.playback_preserves_every_frame()
            ):
                self.statusBar().showMessage(
                    tr('Exact frame decode failed at {v0}: {v1}; retrying sequential decode.', v0=(int(frame_id)), v1=(error or 'empty frame')),
                    5000,
                )
                self.set_playback_state(PlaybackState.PLAYING)
                self.play_next_due_time = time.perf_counter()
                if not self.timer.isActive():
                    self.timer.start()
                return
            self.statusBar().showMessage(
                tr('Exact frame decode failed at {v0}: {v1}; retrying with mpv.', v0=(int(frame_id)), v1=(error or 'empty frame')),
                7000,
            )
            self.begin_mpv_gl_seek(
                int(frame_id),
                update_panels=update_panels,
                step_seek=True,
                final_state=(
                    PlaybackState.PLAYING
                    if return_state == PlaybackState.PLAYING
                    else PlaybackState.PAUSED
                ),
            )
            return
        if getattr(self, '_nearby_picture_failed', set()):
            origin = getattr(self, '_nearby_picture_origin', frame_id)
            self.statusBar().showMessage(tr('Could not decode frame {v0}; showing verified nearby frame {v1}. Annotations were not moved.', v0=(origin), v1=(frame_id)), 10000)
            self._nearby_picture_failed = set()
        if (return_state == PlaybackState.PLAYING and self.mpv_gl_playback_enabled()
                and self.playback_preserves_every_frame() and not self.reverse_playback_active()
                and int(frame_id) < self.session.max_frame):
            self.exact_paused_decoder.prefetch(self.session.video_path, int(frame_id) + 1)
        started_at = time.perf_counter()
        frame_array = np.ascontiguousarray(frame)
        self.frame_cache[int(frame_id)] = frame_array
        while len(self.frame_cache) > self.frame_cache_limit:
            self.frame_cache.popitem(last=False)
        self.canvas.set_defer_mpv_repaint(True, request_update=False)
        try:
            self.show_frame(
                int(frame_id),
                update_panels=update_panels,
                frame_override=frame_array,
                force_gl_video=True,
            )
            self.canvas.set_exact_paused_video_active(True, request_update=False)
        finally:
            self.canvas.set_defer_mpv_repaint(False, request_update=True)
        self.set_playback_state(return_state)
        if self.profiler_enabled():
            self.profiler_records.append(
                f"exact paused commit: frame={int(frame_id)} generation={int(generation)} "
                f"ui={(time.perf_counter() - started_at) * 1000.0:.2f} ms"
            )
        if return_state == PlaybackState.PLAYING:
            if not self.mpv_gl_playback_enabled() or self.reverse_playback_active():
                if self.playback_preserves_every_frame() or resuming_seek:
                    self.reset_playback_clock(int(frame_id))
                else:
                    self.schedule_next_playback_tick()
                if not self.timer.isActive():self.timer.start()
            elif self.playback_preserves_every_frame():
                self.schedule_next_playback_tick()
                if not self.timer.isActive():
                    self.timer.start()
            elif self.mpv_gl_resume_after_seek:
                # The exact decoded frame is already the complete committed
                # surface. Resume through the bounded playback warmup instead
                # of entering a second paused seek that can leave mpv paused
                # while the durable play intent (and button) remains active.
                self.mpv_gl_resume_after_seek = False
                self.start_mpv_gl_correct_speed_warmup(int(frame_id))

    def native_seek_frame(self, frame: int, *, delayed_retry: bool = True) -> None:
        if not self.native_playback_enabled() or not self.mpv_available:
            return
        if self.mpv_gl_playback_enabled() and self.mpv_gl_renderer is not None:
            try:
                self.mpv_gl_renderer.seek_pts(
                    self.frame_to_video_seek_pts(int(frame)) + self.mpv_gl_video_time_offset())
                if delayed_retry:
                    self.queue_native_seek_retries(int(frame))
            except Exception as exc:
                self.statusBar().showMessage(tr('mpv_gl seek failed: {v0}', v0=(exc)))
            return

    def native_set_paused(self, paused: bool) -> None:
        if self.mpv_gl_playback_enabled() and self.mpv_gl_renderer is not None and self.mpv_available:
            try:
                self.mpv_gl_renderer.set_paused(bool(paused))
                self.canvas.update()
            except Exception as exc:
                self.statusBar().showMessage(tr('mpv_gl pause failed: {v0}', v0=(exc)))
            return

    def native_set_speed(self) -> None:
        if self.mpv_gl_playback_enabled() and self.mpv_gl_renderer is not None and self.mpv_available:
            try:
                self.mpv_gl_renderer.set_speed(float(self.playback_speed()))
                self.canvas.update()
            except Exception as exc:
                self.statusBar().showMessage(tr('mpv_gl speed failed: {v0}', v0=(exc)))
            return
