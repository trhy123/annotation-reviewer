from __future__ import annotations
from app.i18n import tr
from PySide6.QtCore import QTimer
from PySide6.QtCore import Slot
from PySide6.QtWidgets import QApplication
from PySide6.QtWidgets import QMessageBox
from concurrent.futures import Future
from rendering.gl_overlay_renderer import RenderMetrics
from rendering.gl_video_renderer import VideoRenderMetrics
from rendering.overlay_data_store import FrameOverlayPacket
from rendering.overlay_data_store import OverlayDataStore
from rendering.overlay_data_store import OverlayStyle
from rendering.overlay_data_store import uid_hash
from rendering.overlay_scheduler import OverlayScheduler
from rendering.overlay_scheduler import automatic_packet_workers
from rendering.reviewer_render import blend_overlay_layers_on_frame
from rendering.reviewer_render import draw_vector_trails_on_frame
from rendering.reviewer_render import rasterize_vector_trails_to_layers
from rendering.reviewer_render import render_display_configured_frame
from rendering.reviewer_render import warp_perspective_gpu
from rendering.trail_overlay_store import TrailModeSpec
from rendering.trail_overlay_store import TrailOverlayStore
from rendering.trail_overlay_store import TrailRenderConfig
from rendering.trail_overlay_store import make_entity_style
from typing import Any
from typing import Callable
from typing import Iterable
import copy
import cv2
import numpy as np
import pandas as pd
import time
from app.config import SELECTED_BOX_FILL_ALPHA


class OverlayMixin:
    def preview_overlay_backend(self) -> str:
        combo = getattr(self, "overlay_preview_backend_combo", None)
        if combo is not None:
            value = str(combo.currentText()).strip().lower()
            if value in {
                "cpu",
                "qt/cpu",
                "qt / cpu",
                "legacy qt/cpu",
                "qt raster",
                "qt/qpainter",
            }:
                return "cpu"
            if value in {"opengl", "gl"}:
                return "opengl"
            return "auto"
        legacy = getattr(self, "overlay_render_mode_combo", None)
        if legacy is None:
            return "cpu"
        value = str(legacy.currentText()).strip().lower()
        return "cpu" if value == "cpu" else "opengl"

    def opengl_overlay_requested(self) -> bool:
        transitioning = (
            getattr(self, "_overlay_backend_transition_active", False)
            and getattr(self, "_overlay_backend_transition_epoch", None)
            == getattr(getattr(self, "canvas", None), "presentation_epoch", 0)
        )
        if self.overlay_gl_disabled_for_session or transitioning:
            return False
        backend = self.preview_overlay_backend()
        return backend in {"auto", "opengl", "gl"}

    def opengl_video_requested(self) -> bool:
        transitioning = (
            getattr(self, "_overlay_backend_transition_active", False)
            and getattr(self, "_overlay_backend_transition_epoch", None)
            == getattr(getattr(self, "canvas", None), "presentation_epoch", 0)
        )
        if self.overlay_gl_disabled_for_session or transitioning:
            return False
        backend = self.preview_overlay_backend()
        return backend in {"auto", "opengl", "gl"}

    def _reset_overlay_backend_state(self) -> tuple[int, int | None, Any]:
        """Invalidate old work before processEvents or a renderer probe can reenter."""
        target = getattr(self, "exact_paused_pending_frame", None)
        return_state = getattr(self, "exact_paused_return_state", None)
        if target is None:
            target = getattr(self, "mpv_gl_pending_frame", None)
            return_state = getattr(self, "mpv_gl_pending_return_state", None)
        self._overlay_backend_transition_active = True
        epoch = self.canvas.reset_overlay_presentation(
            discard_baked_video=bool(self.canvas.overlay_geometry_rasterized),
        )
        self._overlay_backend_transition_epoch = epoch
        self.overlay_packet_generation = self.overlay_scheduler.next_generation(discard_pending=True)
        self.overlay_packet_context_signature = None
        self.overlay_packet_last_frame = None
        self.overlay_packet_requested_frame = 0
        if hasattr(self, "cancel_vector_trail_prefetch"):
            self.cancel_vector_trail_prefetch()
        if hasattr(self, "cancel_idle_layer_cache"):
            self.cancel_idle_layer_cache(clear_memory=False)
        self._preview_trail_layer_cache_key = None
        self._preview_trail_layer_cache = []
        if hasattr(self, "cancel_exact_paused_request"):
            self.cancel_exact_paused_request(clear_visible=False)
        if hasattr(self, "clear_mpv_gl_pending_seek"):
            self.clear_mpv_gl_pending_seek(release_repaint=False)
        self.mpv_gl_live_stage_token = 0
        self.mpv_gl_live_stage_frame = None
        tracking = getattr(self, "tracking_input", None)
        if tracking is not None:
            tracking.gl_packet_key = None
            tracking.gl_packet = None
            tracking.paths_key = None
            tracking._qt_paths_key = None
        return epoch, target, return_state

    def overlay_preview_backend_changed(self, value: str) -> None:
        if getattr(self, "_loading_display_settings", False):
            return
        backend = self.preview_overlay_backend()
        epoch, pending_frame, return_state = self._reset_overlay_backend_state()
        if backend != "cpu":
            self.overlay_gl_disabled_for_session = False
            self.canvas.gl_tracking_error = ''
            self.begin_loading("Checking OpenGL overlay...")
            try:
                QApplication.processEvents()
                if epoch != self.canvas.presentation_epoch:
                    return
                self.canvas.probe_gl_overlay()
            except Exception as exc:
                if epoch != self.canvas.presentation_epoch:
                    return
                answer = QMessageBox.question(
                    self, tr("OpenGL overlay unavailable"),
                    tr('OpenGL overlay initialization failed:\n\n{v0}\n\nUse the Qt raster overlay instead?', v0=(exc)),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.Yes,
                )
                if epoch != self.canvas.presentation_epoch:
                    return
                self.overlay_gl_disabled_for_session = answer == QMessageBox.StandardButton.Yes
                self.set_widget_value_quietly(self.overlay_preview_backend_combo, "Qt raster")
                self.canvas.clear_gl_video()
            finally:
                self.end_loading()
        if epoch != self.canvas.presentation_epoch:
            return
        self._overlay_backend_transition_active = False
        if self.preview_overlay_backend() == "cpu":
            self.canvas.clear_gl_video()
        self.schedule_overlay_snapshot_rebuild("preview backend changed")
        self.sync_display_control_states()
        if pending_frame is not None and self.session.video_path is not None:
            # Do not relabel the old native pixels with the interrupted seek's
            # target. Ask for that clean target again under the new epoch.
            self.request_exact_paused_frame(
                int(pending_frame), update_panels=False, step_seek=False,
                source="overlay-backend-change", return_state=return_state,
            )
        else:
            self.refresh_display()

    def reconfigure_overlay_packet_runtime(self) -> None:
        if not hasattr(self, "overlay_packet_workers_spin"):
            return
        requested_workers = max(0, int(self.overlay_packet_workers_spin.value()))
        effective_workers = automatic_packet_workers() if requested_workers <= 0 else requested_workers
        current = getattr(self, 'overlay_scheduler', None)
        if current is None or int(current.workers) != int(effective_workers):
            replacement = OverlayScheduler(requested_workers, self)
            replacement.packetReady.connect(self.accept_overlay_packet)
            replacement.packetFailed.connect(self.handle_overlay_packet_failure)
            replacement.metricsReady.connect(self.handle_overlay_scheduler_metrics)
            self.overlay_scheduler = replacement
            if current is not None:
                current.close(wait=False)
        cache_mib = max(0, int(self.overlay_packet_cache_mib_spin.value()))
        self.overlay_data_store.packet_cache.set_limit(cache_mib * 1024 * 1024)
        self.trail_overlay_store.geometry_cache.set_limit(
            max(32, cache_mib) * 1024 * 1024
        )
        self.overlay_packet_generation = self.overlay_scheduler.next_generation(discard_pending=True)
        self.overlay_packet_context_signature = None
        self.overlay_packet_last_frame = None

    def trail_overlay_requested(self) -> bool:
        return bool(
            hasattr(self, "trail_before_check")
            and hasattr(self, "trail_after_check")
            and (
                self.trail_before_check.isChecked()
                or self.trail_after_check.isChecked()
            )
        )

    def overlay_snapshot_layer_revision(self, layer: str) -> int:
        if layer == "auto":
            return int(self.overlay_data_store.snapshot_revision())
        if layer == "manual":
            return int(self.overlay_data_store.manual_snapshot_revision())
        if layer == "trail":
            snapshot = self.trail_overlay_store.snapshot
            motion = self.trail_camera_motion()
            if snapshot is not None and snapshot.camera_key == (motion.key if motion is not None else None):
                return int(snapshot.revision)
        return -1

    def schedule_overlay_snapshot_rebuild(
        self,
        reason: str = "",
        *,
        force: bool = False,
        layers: Iterable[str] | None = None,
    ) -> None:
        """Compile independent retained layers without blocking current-frame display."""
        use_gl = self.opengl_overlay_requested()
        if not use_gl and not self.trail_overlay_requested():
            return
        revision = int(self._annotation_revision)
        required_layers = ["auto", "manual"] if use_gl else []
        if self.trail_overlay_requested():
            required_layers.append("trail")
        selected_layers = (
            set(required_layers)
            if layers is None
            else {str(layer) for layer in layers if str(layer) in required_layers}
        )

        # A global annotation revision does not imply that every retained
        # layer changed. Keep immutable arrays for unaffected layers and only
        # advance their revision. Missing layers are still compiled normally.
        for layer in required_layers:
            if layer in selected_layers:
                continue
            if layer == "auto":
                promoted = self.overlay_data_store.promote_snapshot_revision(revision)
            elif layer == "manual":
                promoted = self.overlay_data_store.promote_manual_snapshot_revision(
                    revision
                )
            else:
                promoted = self.trail_overlay_store.promote_snapshot_revision(
                    revision
                )
            if not promoted:
                selected_layers.add(layer)

        if force or int(self.overlay_snapshot_target_revision) != revision:
            self.overlay_snapshot_generation += 1
            self.overlay_snapshot_target_revision = revision
            for future in (
                self.overlay_snapshot_future,
                self.manual_overlay_snapshot_future,
                self.trail_overlay_snapshot_future,
            ):
                if future is not None and not future.done():
                    future.cancel()
            self.overlay_snapshot_future = None
            self.manual_overlay_snapshot_future = None
            self.trail_overlay_snapshot_future = None
        elif self.overlay_snapshot_generation <= 0:
            self.overlay_snapshot_generation = 1
        generation = int(self.overlay_snapshot_generation)

        def cancelled():
            return self._closing or generation != self.overlay_snapshot_generation

        requested_layers = required_layers
        future_names = {
            "auto": "overlay_snapshot_future",
            "manual": "manual_overlay_snapshot_future",
            "trail": "trail_overlay_snapshot_future",
        }
        revision_names = {
            "auto": "overlay_snapshot_build_revision",
            "manual": "manual_overlay_snapshot_build_revision",
            "trail": "trail_overlay_snapshot_build_revision",
        }

        layers_to_build: list[str] = []
        for layer in requested_layers:
            if layer not in selected_layers:
                continue
            if not force and self.overlay_snapshot_layer_revision(layer) == revision:
                continue
            future = getattr(self, future_names[layer])
            build_revision = int(getattr(self, revision_names[layer]))
            if (
                not force
                and future is not None
                and not future.done()
                and build_revision == revision
            ):
                continue
            layers_to_build.append(layer)

        if not layers_to_build:
            return

        source: pd.DataFrame | None = None
        manual_source: dict[int, tuple[dict[str, Any], ...]] | None = None
        if any(layer in {"auto", "trail"} for layer in layers_to_build):
            source = self.session.working_df
            if source is None:
                source = pd.DataFrame()
            else:
                # Create one stable structural view only when a new worker is
                # actually submitted. Repeating this copy from every frame
                # while an earlier build is in flight stalls long bouts.
                source = source.copy(deep=False)
        if any(layer in {"manual", "trail"} for layer in layers_to_build):
            manual_source = {
                int(frame_id): tuple(points or ())
                for frame_id, points in self.manual_points_by_frame.items()
            }

        for layer in layers_to_build:
            setattr(self, revision_names[layer], revision)
            started_at = time.perf_counter()

            if layer == "auto":
                compile_layer = lambda frame_source=source: OverlayDataStore.compile_dataframe(
                    frame_source if frame_source is not None else pd.DataFrame(),
                    revision=revision,
                    cancelled=cancelled,
                )
            elif layer == "manual":
                compile_layer = lambda points_source=manual_source: OverlayDataStore.compile_manual_points(
                    points_source or {},
                    revision=revision,
                )
            else:
                if not use_gl:
                    from rendering.qt_trail_raster import warm_trail_raster
                    warm_trail_raster()
                camera_motion = self.trail_camera_motion()
                compile_layer = lambda frame_source=source, points_source=manual_source, motion=camera_motion: TrailOverlayStore.compile_sources(
                    frame_source if frame_source is not None else pd.DataFrame(),
                    points_source or {},
                    revision=revision,
                    cancelled=cancelled,
                    camera_motion=motion,
                )

            future = self.overlay_snapshot_executor.submit(compile_layer)
            setattr(self, future_names[layer], future)

            def complete(
                done: Future[Any],
                *,
                layer_name: str = layer,
                generation_id: int = generation,
                started: float = started_at,
                build_reason: str = reason,
            ) -> None:
                try:
                    snapshot = done.result()
                except Exception as exc:
                    if self._closing or generation_id != self.overlay_snapshot_generation:
                        return
                    self.overlaySnapshotLayerFailed.emit(
                        layer_name,
                        generation_id,
                        f"{build_reason}: {exc}",
                    )
                    return
                if self._closing or generation_id != self.overlay_snapshot_generation:
                    return
                self.overlaySnapshotLayerReady.emit(
                    layer_name,
                    snapshot,
                    generation_id,
                    max(0.0, (time.perf_counter() - started) * 1000.0),
                )

            future.add_done_callback(complete)

    def retained_overlay_snapshot_ready(self, *, include_trail: bool = False) -> bool:
        revision = int(self._annotation_revision)
        ready = bool(
            self.overlay_data_store.snapshot_revision() == revision
            and self.overlay_data_store.manual_snapshot_revision() == revision
        )
        if include_trail:
            ready = ready and self.overlay_snapshot_layer_revision("trail") == revision
        return ready

    @Slot(str, object, int, float)
    def accept_overlay_snapshot_layer(
        self,
        layer: str,
        snapshot: Any,
        generation: int,
        elapsed_ms: float,
    ) -> None:
        if self._closing:
            return
        if int(generation) != int(self.overlay_snapshot_generation):
            return
        if int(getattr(snapshot, "revision", -1)) != int(self._annotation_revision):
            return
        if layer == "auto":
            self.overlay_data_store.install_snapshot(snapshot)
            self.overlay_snapshot_build_revision = -1
        elif layer == "manual":
            self.overlay_data_store.install_manual_snapshot(snapshot)
            self.manual_overlay_snapshot_build_revision = -1
        elif layer == "trail":
            self.trail_overlay_snapshot_build_revision = -1
            motion = self.trail_camera_motion()
            if snapshot.camera_key != (motion.key if motion is not None else None):
                self.schedule_overlay_snapshot_rebuild("Camera motion changed", layers=("trail",))
                return
            snapshot = self.patch_continuous_trail_snapshot(snapshot)
            self.trail_overlay_store.install_snapshot(snapshot)
        else:
            return
        if self.profiler_enabled():
            self.profiler_records.append(
                f"snapshot {layer}: revision={int(self._annotation_revision)} "
                f"compile={float(elapsed_ms):.2f} ms"
            )
        # JIT packets already keep the UI usable. Replace them with retained
        # packets only while paused and never interfere with an in-flight seek.
        if (
            (self.opengl_overlay_requested() or layer == "trail")
            and self.session.video_path is not None
            and not self.timer.isActive()
            and self.mpv_gl_pending_frame is None
        ):
            QTimer.singleShot(
                0,
                lambda expected_revision=int(self._annotation_revision), expected_epoch=int(self.canvas.presentation_epoch): (
                    self.show_frame(self.current_frame, update_panels=False)
                    if (int(self._annotation_revision) == expected_revision
                        and int(self.canvas.presentation_epoch) == expected_epoch)
                    else None
                ),
            )

    @Slot(str, int, str)
    def handle_overlay_snapshot_layer_failure(
        self,
        layer: str,
        generation: int,
        message: str,
    ) -> None:
        if int(generation) != int(self.overlay_snapshot_generation):
            return
        if layer == "auto":
            self.overlay_snapshot_build_revision = -1
        elif layer == "manual":
            self.manual_overlay_snapshot_build_revision = -1
        elif layer == "trail":
            self.trail_overlay_snapshot_build_revision = -1
        self.statusBar().showMessage(
            tr('Overlay {v0} index build failed: {v1}', v0=(layer), v1=(message)),
            8000,
        )

    def current_overlay_style(self, *, playing: bool) -> OverlayStyle:
        lab = getattr(getattr(self, 'inference_ui', None), 'lab', None)
        show_labels = self.track_labels_check.isChecked() and not (lab and lab.active())
        show_ids = bool(self.ids_check.isChecked() and ((not playing) or self.ids_while_playing_check.isChecked()))
        show_confidence = bool(
            self.confidence_check.isChecked()
            and ((not playing) or self.confidence_while_playing_check.isChecked())
        )
        return OverlayStyle(
            marker_mode=(
                "point"
                if self.point_shape_check.isChecked()
                else ("box" if self.box_shape_check.isChecked() else "none")
            ),
            box_width=float(self.box_thickness_spin.value()),
            point_size=float(self.point_size_spin.value()),
            point_fill=bool(self.point_fill_check.isChecked()),
            point_fill_use_id=bool(self.point_fill_use_id_check.isChecked()),
            point_fill_rgba=(
                *self.color_tuple(self.point_fill_color),
                max(0, min(255, int(self.point_fill_alpha_spin.value()))),
            ),
            show_ids=show_ids,
            show_confidence=show_confidence,
            id_font_size=float(self.id_font_size_spin.value()),
            id_font_weight=int(self.id_font_weight_spin.value()),
            id_outline_width=float(self.id_outline_width_spin.value()),
            id_outline_rgba=(*self.color_tuple(self.id_outline_color), 255),
            selected_alpha=int(SELECTED_BOX_FILL_ALPHA),
            id_colors=dict(self.id_color_overrides),
            class_colors=dict(self.class_colors),
            box_styles=self.marker_box_styles(),
            show_track_ends=self.track_ends_check.isChecked(),
            track_labels=dict(self.session.working_track_labels) if show_labels else {},
            text_placements=self.track_text_placements(),
        )

    @Slot(str)
    def report_trail_shader_status(self, message):
        if not hasattr(self,'trail_shader_status'):
            return
        if self.trail_shader_status.text() != tr(message):
            self.trail_shader_status.setText(tr(message))
            self.trail_shader_status.setToolTip(tr(message))
            if 'fallback' in message.lower():
                self.statusBar().showMessage(tr(message),8000)

    def trail_shader_changed(self, _value=None):
        if not hasattr(self,'trail_shader_status'):
            return
        if not self.trail_shader_check.isChecked():
            message='Shader: off (existing trail renderer)'
        elif not self.opengl_overlay_requested():
            message='Shader fallback: Qt raster preview; OpenGL export can still use the shader.'
        else:
            message='Shader: ready (OpenGL)'
        self.report_trail_shader_status(message)
        if hasattr(self,'tracking_input'):
            self.tracking_input.paths_key=None
            self.tracking_input.gl_packet_key=None
        self.invalidate_trail_preview_cache()

    def current_trail_render_config(self) -> TrailRenderConfig:
        binding_scope = self.selected_binding_trail_scope()

        def mode_spec(mode: str) -> TrailModeSpec:
            before = mode == "before"
            enabled = bool(
                self.trail_before_check.isChecked()
                if before
                else self.trail_after_check.isChecked()
            )
            automatic_ids = tuple(sorted(self.trail_ids_for_mode(mode)))
            manual_names = tuple(sorted(self.trail_manual_names_for_mode(mode)))
            uniform = bool(
                self.before_apply_color_all_check.isChecked()
                if before
                else self.after_apply_color_all_check.isChecked()
            )
            near_rgb = self.color_tuple(
                self.before_start_color if before else self.after_start_color
            )
            far_rgb = self.color_tuple(
                self.before_end_color if before else self.after_end_color
            )
            far_hsv = self.trail_far_hsv_delta(mode)
            automatic_styles = {
                int(track_id): make_entity_style(
                    self.id_rgb(int(track_id)),
                    uniform=uniform,
                    near_rgb=near_rgb,
                    far_rgb=far_rgb,
                    far_hsv=far_hsv,
                )
                for track_id in automatic_ids
            }
            manual_styles = {
                str(name): make_entity_style(
                    self.manual_name_rgb(str(name)),
                    uniform=uniform,
                    near_rgb=near_rgb,
                    far_rgb=far_rgb,
                    far_hsv=far_hsv,
                )
                for name in manual_names
            }
            allowed_ranges = tuple(binding_scope.get("ranges", ())) if binding_scope else ()
            return TrailModeSpec(
                enabled=enabled,
                simple=bool(
                    self.before_trail_simple_check.isChecked()
                    if before
                    else self.after_trail_simple_check.isChecked()
                ),
                frame_limit=self.trail_frame_limit(mode),
                far_at=self.trail_far_at(mode),
                extra_frame_bounds=self.pending_trail_frame_bounds() if before else None,
                automatic_ids=automatic_ids,
                manual_names=manual_names,
                automatic_styles=automatic_styles,
                manual_styles=manual_styles,
                near_alpha=float(
                    self.before_start_alpha_spin.value()
                    if before
                    else self.after_start_alpha_spin.value()
                ),
                far_alpha=float(
                    self.before_end_alpha_spin.value()
                    if before
                    else self.after_end_alpha_spin.value()
                ),
                near_width=float(
                    self.before_start_width_spin.value()
                    if before
                    else self.after_start_width_spin.value()
                ),
                far_width=float(
                    self.before_end_width_spin.value()
                    if before
                    else self.after_end_width_spin.value()
                ),
                line_style=self.display_control_text(
                    self.before_style_edit if before else self.after_style_edit
                ).strip().lower(),
                allowed_ranges=allowed_ranges,
                frame_ranges=self.trail_allowed_frame_ranges(mode),
                range_automatic_ids=tuple(
                    sorted(binding_scope.get("auto_ids", ()))
                    if binding_scope
                    else ()
                ),
                range_manual_names=tuple(
                    sorted(binding_scope.get("manual_names", ()))
                    if binding_scope
                    else ()
                ),
            )

        return TrailRenderConfig(
            before=mode_spec("before"),
            after=mode_spec("after"),
            shader=hasattr(self,"trail_shader_check") and self.trail_shader_check.isChecked(),
        )

    def packet_manual_points(self, frame_id: int) -> list[dict[str, Any]]:
        lab = getattr(getattr(self, 'inference_ui', None), 'lab', None)
        if lab is not None and lab.active():
            return []
        colors = self.all_manual_id_colors()
        result: list[dict[str, Any]] = []
        for source in self.manual_points_by_frame.get(int(frame_id), []):
            point = dict(source)
            name = str(point.get("name") or point.get("manual_track_name") or "").strip()
            point["manual_track_name"] = name
            point["selected"] = not self.canvas.file_preview_active() and self.manual_point_key(point) in self.selected_manual_keys
            if name in colors:
                point["color"] = tuple(colors[name])
            result.append(point)
        return result

    def packet_gl_dynamic_items(
        self,
        frame_id: int,
        *,
        include_base: bool,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Capture one frame's immutable JIT Overlay input on the GUI thread."""
        frame_i = int(frame_id)
        lab = getattr(getattr(self, 'inference_ui', None), 'lab', None)
        if lab is not None and lab.active():
            return [], copy.deepcopy(lab.rows(frame_i))
        base_items: list[dict[str, Any]] = []
        dynamic_items: list[dict[str, Any]] = []
        if include_base:
            rows = self.session.frame_rows(frame_i, drawable_only=True)
            base_items = rows.to_dict("records") if not rows.empty else []
            base_items = self.filter_authoritative_binding_final_items(
                frame_i,
                base_items,
            )
            frame_preview_uids = set(
                self._manual_match_preview_uids_by_frame.get(frame_i, ())
            )
            if frame_preview_uids:
                match_names_by_uid = self._manual_match_name_by_uid_cache
                for item in base_items:
                    uid = str(item.get("_review_uid", ""))
                    if uid in frame_preview_uids:
                        item["_binding_candidate_preview"] = True
                        item["manual_match_status"] = "matched_preview"
                        item["manual_identity"] = match_names_by_uid.get(
                            uid,
                            "preview",
                        )
            dynamic_items.extend(base_items)
        if self.manual_match_preview_active:
            dynamic_items.extend(
                copy.deepcopy(
                    self.consumed_source_preview_rows_by_frame.get(frame_i, [])
                )
            )
            dynamic_items.extend(
                copy.deepcopy(
                    self.manual_candidate_preview_rows_by_frame.get(frame_i, [])
                )
            )
        dynamic_items.extend(
            copy.deepcopy(self.inference_preview_rows(frame_i))
        )
        return base_items, dynamic_items

    def packet_match_colors(
        self,
        frame_id: int | None = None,
        *,
        manual_colors: dict[str, tuple[int, int, int]] | None = None,
    ) -> dict[int, tuple[int, int, int, int]]:
        if frame_id is None:
            preview_uids: Iterable[str] = self.manual_match_preview_uids
        else:
            preview_uids = self._manual_match_preview_uids_by_frame.get(
                int(frame_id),
                (),
            )
        if not preview_uids:
            return {}
        if manual_colors is None:
            manual_colors = self.all_manual_id_colors()
        result: dict[int, tuple[int, int, int, int]] = {}
        for raw_uid in preview_uids:
            name = str(self._manual_match_name_by_uid_cache.get(str(raw_uid), "")).strip()
            rgb = manual_colors.get(name)
            if rgb is None:
                continue
            result[int(uid_hash(raw_uid))] = (int(rgb[0]), int(rgb[1]), int(rgb[2]), 255)
        return result

    def authoritative_binding_final_uid_hashes(
        self,
        frame_id: int,
    ) -> frozenset[int] | None:
        """Return Final UIDs confirmed by the current Binding snapshot.

        ``None`` means that Binding preview is inactive and persisted Final
        rows should be rendered normally.  While Match is active, an empty
        set is meaningful: stale/orphan derived rows must not be presented as
        confirmed results for that frame.
        """
        if not bool(self.manual_match_preview_active):
            return None
        snapshot = self.manual_binding_model.view_snapshot
        if int(snapshot.revision) != int(
            self._binding_final_uid_hashes_cache_revision
        ):
            by_frame: dict[int, set[int]] = {}
            for state in snapshot.frames.values():
                if not str(state.review_state).startswith("Confirmed"):
                    continue
                final_uid = str(state.final_uid or "").strip()
                if not final_uid:
                    continue
                by_frame.setdefault(int(state.frame), set()).add(
                    int(uid_hash(final_uid))
                )
            self._binding_final_uid_hashes_by_frame = {
                int(frame): frozenset(values)
                for frame, values in by_frame.items()
            }
            self._binding_final_uid_hashes_cache_revision = int(
                snapshot.revision
            )
        return self._binding_final_uid_hashes_by_frame.get(
            int(frame_id),
            frozenset(),
        )

    def filter_authoritative_binding_final_items(
        self,
        frame_id: int,
        items: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Remove orphan Binding-derived rows from raster/vector previews."""
        allowed = self.authoritative_binding_final_uid_hashes(int(frame_id))
        if allowed is None:
            return items
        return [
            item
            for item in items
            if not bool(item.get("_bind_derived", False))
            or int(uid_hash(item.get("_review_uid") or item.get("row_uid")))
            in allowed
        ]

    def tracking_hidden_ids(self, frame_id):
        ctrl = getattr(self, 'tracking_controller', None)
        if ctrl is None or ctrl.buffer is None:
            return ()
        if frame_id in ctrl.buffer.rows or frame_id in ctrl.buffer.deleted or (frame_id==self.current_frame and
                (ctrl.armed or ctrl.panel.edit_template.isChecked() or (ctrl.busy and not ctrl.template_ready))):
            return (ctrl.buffer.track_id,)
        return ()

    def build_overlay_packet(
        self,
        frame_id: int,
        *,
        generation: int,
        style: OverlayStyle,
        trails: list[dict[str, Any]] | None,
        trail_config: TrailRenderConfig | None,
        manual_points: list[dict[str, Any]] | None,
        dynamic_items: list[dict[str, Any]],
        use_snapshot: bool,
        selected_uids: set[str],
        selected_track_ids: set[int] | None = None,
        matched_uid_colors: dict[int, tuple[int, int, int, int]] | None = None,
        image_size: tuple[int, int] | None = None,
        cache_token: tuple[int, int] | None = None,
    ) -> FrameOverlayPacket:
        lab = getattr(getattr(self, 'inference_ui', None), 'lab', None)
        preview = lab is not None and lab.active()
        if preview:
            use_snapshot = False
            selected_uids = {str(row['_review_uid']) for row in dynamic_items if row.get('_preview_key') in lab.selected_keys}
            selected_track_ids = set()
            matched_uid_colors = {}
            manual_points, trail_config = [], None
            if trails is None:
                from ui.preview_tables import trails as preview_trails
                trails = preview_trails(self, lab, frame_id)
        file_preview = self.canvas.file_preview_active()
        if file_preview:
            selected_uids = selected_track_ids = ()
        width, height = image_size or (
            max(1, int(self.session.width or 1)),
            max(1, int(self.session.height or 1)),
        )
        trail_geometry = (
            self.trail_overlay_store.build_geometry(int(frame_id), trail_config, self.trail_camera_motion())
            if trail_config is not None and trail_config.enabled
            else None
        )
        return self.overlay_data_store.build_packet(
            int(frame_id),
            generation=int(generation),
            image_size=(width, height),
            style=style,
            selected_uid_hashes=(int(uid_hash(value)) for value in selected_uids),
            selected_track_ids=(int(value) for value in (selected_track_ids or set())),
            dynamic_items=dynamic_items,
            manual_points=manual_points,
            selected_manual_keys=() if preview or file_preview else self.selected_manual_keys,
            manual_id_colors=self.all_manual_id_colors(),
            trails=trails or (),
            trail_geometry=trail_geometry,
            use_snapshot=bool(use_snapshot),
            matched_uid_colors=matched_uid_colors or {},
            authoritative_binding_final_uid_hashes=(
                () if preview else self.authoritative_binding_final_uid_hashes(int(frame_id))
            ),
            cache_token=cache_token,
            hidden_track_ids=() if preview else self.tracking_hidden_ids(frame_id),
        )

    def overlay_packet_signature(
        self,
        style: OverlayStyle,
        trail_config: TrailRenderConfig | None,
    ) -> tuple[Any, ...]:
        lab = getattr(getattr(self, 'inference_ui', None), 'lab', None)
        motion = self.trail_camera_motion()
        motion_key = motion.key if motion is not None else None
        if lab is not None and lab.active():
            return ('preview', int(self.canvas.presentation_epoch), lab.source.signature(), frozenset(lab.selected_keys), lab.isolate_focus,
                    style.cache_key(), self.vector_trail_style_signature(), motion_key)
        manual_keys = tuple(
            sorted(
                (
                    str(name),
                    -1 if frame is None else int(frame),
                    -1 if order is None else int(order),
                )
                for name, frame, order in self.selected_manual_keys
            )
        )
        return (
            int(self.canvas.presentation_epoch),
            self.canvas.file_preview_active(),
            int(self._annotation_revision),
            (self.tracking_controller.buffer.token, self.tracking_controller.buffer.version) if getattr(self, "tracking_controller", None) and self.tracking_controller.buffer else None,
            style.cache_key(),
            trail_config.cache_key() if trail_config is not None else None,
            motion_key,
            tuple(sorted(int(value) for value in self.selected_track_ids)),
            tuple(sorted(str(value) for value in self.selected_uids)),
            manual_keys,
            int(self._manual_match_preview_revision),
            bool(self.manual_match_preview_active),
            bool(
                not hasattr(self, "overlay_gpu_geometry_check")
                or self.overlay_gpu_geometry_check.isChecked()
            ),
            bool(
                not hasattr(self, "overlay_gpu_trail_check")
                or self.overlay_gpu_trail_check.isChecked()
            ),
            bool(
                not hasattr(self, "overlay_gpu_text_check")
                or self.overlay_gpu_text_check.isChecked()
            ),
        )

    def prepare_overlay_packet_generation(
        self,
        frame_id: int,
        *,
        style: OverlayStyle,
        trail_config: TrailRenderConfig | None,
    ) -> int:
        signature = self.overlay_packet_signature(style, trail_config)
        previous = self.overlay_packet_last_frame
        context_changed = signature != self.overlay_packet_context_signature
        jumped = previous is not None and abs(int(frame_id) - int(previous)) > 1
        if context_changed or jumped or int(self.overlay_packet_generation) <= 0:
            self.overlay_packet_generation = self.overlay_scheduler.next_generation(
                discard_pending=True
            )
            self.overlay_packet_context_signature = signature
        self.overlay_packet_last_frame = int(frame_id)
        return int(self.overlay_packet_generation)

    def request_overlay_packet_prefetch(
        self,
        frame_id: int,
        *,
        generation: int,
        style: OverlayStyle,
        trail_config: TrailRenderConfig | None = None,
    ) -> None:
        revision = int(self._annotation_revision)
        if not hasattr(self, "overlay_packet_prefetch_frames_spin"):
            return
        count = max(0, int(self.overlay_packet_prefetch_frames_spin.value()))
        if count <= 0:
            return
        last = min(int(self.session.max_frame), int(frame_id) + count)
        frames = list(range(int(frame_id) + 1, last + 1))
        if not frames:
            return
        known_frames = self.overlay_scheduler.generation_known_frames(int(generation))
        frames = [frame for frame in frames if int(frame) not in known_frames]
        if not frames:
            return
        image_size = (max(1, int(self.session.width or 1)), max(1, int(self.session.height or 1)))
        store = self.overlay_data_store
        auto_snapshot_ready = store.snapshot_revision() == revision
        lab = getattr(getattr(self, 'inference_ui', None), 'lab', None)
        if lab is not None and lab.active():
            auto_snapshot_ready = False
        manual_snapshot_ready = store.manual_snapshot_revision() == revision
        if lab is not None and lab.active():
            manual_snapshot_ready = False
            trail_config = None
        selected_tracks = tuple(sorted(int(value) for value in self.selected_track_ids))
        selected_uids = tuple(
            sorted(int(uid_hash(value)) for value in self.selected_uids)
        )
        selected_manual = tuple(self.selected_manual_keys)
        if self.canvas.file_preview_active():
            selected_tracks = selected_uids = selected_manual = ()
        manual_colors = self.all_manual_id_colors()
        match_colors_by_frame = {
            int(target_frame): self.packet_match_colors(
                int(target_frame),
                manual_colors=manual_colors,
            )
            for target_frame in frames
        }
        authoritative_final_hashes_by_frame = {
            int(target_frame): self.authoritative_binding_final_uid_hashes(
                int(target_frame)
            )
            for target_frame in frames
        }
        if lab is not None and lab.active():
            selected_tracks = selected_uids = selected_manual = ()
            match_colors_by_frame = {}
            authoritative_final_hashes_by_frame = {}
        dynamic_items_by_frame: dict[int, list[dict[str, Any]]] = {}
        manual_points_by_frame: dict[int, list[dict[str, Any]] | None] = {}
        if not auto_snapshot_ready or self.manual_match_preview_active or self.temporary_inference_rows_by_frame or getattr(self, "_raw_preview_cache", None):
            for target_frame in frames:
                _base, dynamic = self.packet_gl_dynamic_items(
                    int(target_frame),
                    include_base=not auto_snapshot_ready,
                )
                dynamic_items_by_frame[int(target_frame)] = dynamic
        if not manual_snapshot_ready:
            manual_points_by_frame = {
                int(target_frame): self.packet_manual_points(int(target_frame))
                for target_frame in frames
            }

        motion = self.trail_camera_motion()
        preview_trails_by_frame = {}
        preview_selected_by_frame = {}
        if lab is not None and lab.active():
            from ui.preview_tables import trails as preview_trails
            manual_points_by_frame = {int(frame): [] for frame in frames}
            for target_frame in frames:
                preview_trails_by_frame[target_frame] = preview_trails(self, lab, target_frame)
                preview_selected_by_frame[target_frame] = tuple(
                    int(uid_hash(row['_review_uid']))
                    for row in dynamic_items_by_frame.get(target_frame, ())
                    if row.get('_preview_key') in lab.selected_keys)

        def factory(target_frame: int, packet_generation: int) -> Callable[[], FrameOverlayPacket]:
            return lambda: store.build_packet(
                target_frame,
                generation=packet_generation,
                image_size=image_size,
                style=style,
                selected_uid_hashes=preview_selected_by_frame.get(target_frame, selected_uids),
                selected_track_ids=selected_tracks,
                dynamic_items=dynamic_items_by_frame.get(int(target_frame), ()),
                manual_points=manual_points_by_frame.get(int(target_frame)),
                selected_manual_keys=selected_manual,
                manual_id_colors=manual_colors,
                trails=preview_trails_by_frame.get(target_frame, ()),
                trail_geometry=(
                    self.trail_overlay_store.build_geometry(
                        int(target_frame),
                        trail_config,
                        motion,
                    )
                    if trail_config is not None and trail_config.enabled
                    else None
                ),
                matched_uid_colors=match_colors_by_frame.get(int(target_frame), {}),
                authoritative_binding_final_uid_hashes=(
                    authoritative_final_hashes_by_frame.get(int(target_frame))
                ),
                use_snapshot=bool(auto_snapshot_ready),
                cache_token=(int(revision), int(packet_generation)),
            )

        self.overlay_scheduler.prefetch(frames, factory, generation=generation)

    @Slot(object)
    def accept_overlay_packet(self, packet: FrameOverlayPacket) -> None:
        sender = self.sender()
        if isinstance(sender, OverlayScheduler) and sender is not self.overlay_scheduler:
            # A replaced scheduler can emit a numerically identical generation.
            return
        if int(packet.generation) != int(self.overlay_packet_generation):
            return
        if int(packet.frame_id) != int(self.current_frame):
            return
        if not self.opengl_overlay_requested():
            return
        if (
            self.mpv_gl_pending_frame is not None
            or bool(getattr(self.canvas, "_composite_commit_active", False))
        ):
            # The scheduler already retains this packet in its cache. During
            # an exact paused seek it must not publish the target Overlay
            # before the matching retained mpv surface is ready.
            return
        current_packet = getattr(self.canvas, "gl_overlay_packet", None)
        if (
            getattr(self.canvas, "gl_overlay_enabled", False)
            and current_packet is not None
            and int(current_packet.frame_id) == int(packet.frame_id)
        ):
            # show_frame() synchronously builds the authoritative current-frame
            # packet so video and Overlay are committed in one paint state.
            # A later prefetch result may omit dynamic preview rows; keep it in
            # the packet cache, but never let it replace the complete packet.
            return
        self.overlay_packet_requested_frame = int(packet.frame_id)
        self.canvas.set_gl_overlay_packet(
            packet,
            enabled=True,
            draw_geometry=bool(
                not hasattr(self, "overlay_gpu_geometry_check")
                or self.overlay_gpu_geometry_check.isChecked()
            ),
            draw_trails=bool(
                not hasattr(self, "overlay_gpu_trail_check")
                or self.overlay_gpu_trail_check.isChecked()
            ),
            draw_text=bool(
                not hasattr(self, "overlay_gpu_text_check")
                or self.overlay_gpu_text_check.isChecked()
            ),
            presentation_epoch=int(self.canvas.presentation_epoch),
        )

    @Slot(int, int, str)
    def handle_overlay_packet_failure(self, frame_id: int, generation: int, message: str) -> None:
        if int(generation) != int(self.overlay_packet_generation):
            return
        self.statusBar().showMessage(tr('Overlay packet failed at frame {v0}: {v1}', v0=(frame_id), v1=(message)), 8000)

    @Slot(dict)
    def handle_overlay_scheduler_metrics(self, metrics: dict[str, Any]) -> None:
        if not self.profiler_enabled():
            return
        pending = int(metrics.get("packet_pending", 0))
        stale = int(metrics.get("packet_stale", 0))
        built = max(1, int(metrics.get("packet_built", 0)))
        self.profiler_records.append(
            f"overlay scheduler: pending={pending} stale={stale} "
            f"build_avg={float(metrics.get('packet_build_ms', 0.0)) / built:.2f} ms "
            f"wait_avg={float(metrics.get('packet_queue_wait_ms', 0.0)) / built:.2f} ms "
            f"duplicates={int(metrics.get('packet_duplicates', 0))}"
        )

    @Slot(object)
    def handle_gl_overlay_metrics(self, metrics: RenderMetrics) -> None:
        if not self.profiler_enabled():
            return
        self.profiler_records.append(
            f"overlay GL: upload={int(metrics.upload_bytes)} B/{float(metrics.upload_ms):.2f} ms "
            f"geometry={float(metrics.geometry_ms):.2f} ms text={float(metrics.text_ms):.2f} ms "
            f"draws={int(metrics.draw_calls)}"
        )

    @Slot(object)
    def handle_gl_video_metrics(self, metrics: VideoRenderMetrics) -> None:
        if not self.profiler_enabled():
            return
        self.profiler_records.append(
            f"video GL: upload={int(metrics.upload_bytes)} B/{float(metrics.upload_ms):.2f} ms "
            f"draw={float(metrics.draw_ms):.2f} ms"
        )

    @Slot(str)
    def handle_gl_video_failure(self, message: str) -> None:
        if self.video_gl_error_dialog_active or self.overlay_gl_disabled_for_session:
            return
        self.video_gl_error_dialog_active = True
        failure_epoch = int(self.canvas.presentation_epoch)

        def ask() -> None:
            try:
                if failure_epoch != int(self.canvas.presentation_epoch):
                    return
                answer = QMessageBox.question(
                    self,
                    tr("OpenGL video upload unavailable"),
                    tr('OpenGL PBO video upload or rendering failed:\n\n{v0}\n\nFall back to the QImage/Qt raster video path for this session?', v0=(message)),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.Yes,
                )
                if answer == QMessageBox.StandardButton.Yes and failure_epoch == int(self.canvas.presentation_epoch):
                    self.overlay_gl_disabled_for_session = True
                    combo = getattr(self, "overlay_preview_backend_combo", None)
                    if combo is not None:
                        self.set_widget_value_quietly(combo, "Qt raster")
                    self.overlay_preview_backend_changed("Qt raster")
            finally:
                self.video_gl_error_dialog_active = False

        QTimer.singleShot(0, ask)

    @Slot(str)
    def handle_gl_overlay_failure(self, message: str) -> None:
        if self.overlay_gl_error_dialog_active or self.overlay_gl_disabled_for_session:
            return
        self.overlay_gl_error_dialog_active = True
        failure_epoch = int(self.canvas.presentation_epoch)

        def ask() -> None:
            try:
                if failure_epoch != int(self.canvas.presentation_epoch):
                    return
                answer = QMessageBox.question(
                    self,
                    tr("OpenGL overlay unavailable"),
                    tr('OpenGL overlay initialization or rendering failed:\n\n{v0}\n\nFall back to the Qt raster overlay for this session?', v0=(message)),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.Yes,
                )
                if answer == QMessageBox.StandardButton.Yes and failure_epoch == int(self.canvas.presentation_epoch):
                    self.overlay_gl_disabled_for_session = True
                    combo = getattr(self, "overlay_preview_backend_combo", None)
                    if combo is not None:
                        self.set_widget_value_quietly(combo, "Qt raster")
                    self.overlay_preview_backend_changed("Qt raster")
            finally:
                self.overlay_gl_error_dialog_active = False

        QTimer.singleShot(0, self, ask)

    def invalidate_manual_overlay_caches(
        self,
        *,
        refresh: bool = False,
        schedule: bool = True,
    ) -> None:
        if hasattr(self, "_binding_segments_cache"):
            self._binding_segments_cache.clear()
        self._manual_rows_cache_key = None
        self._manual_rows_cache = pd.DataFrame()
        self._vector_trail_points_cache_key = None
        self._vector_trail_points_cache = {}
        self._vector_trails_frame_cache_key = None
        self._vector_trails_frame_cache = []
        if hasattr(self, "_vector_trails_lru_cache"):
            self._vector_trails_lru_cache.clear()
        if hasattr(self, "cancel_vector_trail_prefetch"):
            self.cancel_vector_trail_prefetch()
        self._preview_trail_layer_cache_key = None
        self._preview_trail_layer_cache = []
        if (
            schedule
            and
            hasattr(self, 'overlay_data_store')
            and hasattr(self, "overlay_snapshot_executor")
            and self.session.video_path is not None
        ):
            self.schedule_overlay_snapshot_rebuild(
                "manual overlay data changed",
                force=True,
            )
        if refresh:
            self.refresh_display()

    def invalidate_binding_overlay_caches(
        self,
        *,
        refresh: bool = False,
        schedule: bool = True,
    ) -> None:
        """Invalidate only layers changed by Match/Binding transactions."""
        if hasattr(self, "_binding_segments_cache"):
            self._binding_segments_cache.clear()
        self._binding_final_uid_hashes_cache_revision = -1
        self._binding_final_uid_hashes_by_frame = {}
        self._vector_trail_points_cache_key = None
        self._vector_trail_points_cache = {}
        self._vector_trails_frame_cache_key = None
        self._vector_trails_frame_cache = []
        if hasattr(self, "_vector_trails_lru_cache"):
            self._vector_trails_lru_cache.clear()
        if hasattr(self, "cancel_vector_trail_prefetch"):
            self.cancel_vector_trail_prefetch()
        self._preview_trail_layer_cache_key = None
        self._preview_trail_layer_cache = []
        if hasattr(self, 'overlay_data_store'):
            self.overlay_data_store.invalidate(
                "auto",
                "match",
                "selection",
                "trail",
            )
        if hasattr(self, 'trail_overlay_store'):
            self.trail_overlay_store.geometry_cache.clear()
        if (
            schedule
            and
            hasattr(self, 'overlay_data_store')
            and hasattr(self, "overlay_snapshot_executor")
            and self.session.video_path is not None
        ):
            changed_layers = ["auto"]
            if self.trail_overlay_requested():
                changed_layers.append("trail")
            self.schedule_overlay_snapshot_rebuild(
                "binding overlay data changed",
                force=True,
                layers=changed_layers,
            )
        if refresh:
            self.refresh_display()

    def preview_rasterize_trails(self, frame: np.ndarray, trails: list[dict[str, Any]]) -> tuple[np.ndarray, bool]:
        if frame is None or not trails:
            return frame, False
        use_gpu = self.preview_gpu_overlay_enabled()
        cache_key: tuple[Any, ...] | None = None
        cache_enabled = bool(getattr(self, "overlay_cache_layers_check", None) is not None and self.overlay_cache_layers_check.isChecked())
        idle_cache_enabled = bool(cache_enabled and self.idle_layer_cache_enabled())
        workers = max(1, int(self.overlay_preview_workers_spin.value()) if hasattr(self, "overlay_preview_workers_spin") else 1)
        use_gpu_raster = bool(use_gpu and getattr(self, "gpu_trail_raster_check", None) is not None and self.gpu_trail_raster_check.isChecked())
        vector_key = self._vector_trails_frame_cache_key
        static_simple_trails = bool(isinstance(vector_key, tuple) and vector_key and vector_key[0] == "simple-static")
        if cache_enabled and not self.camera_expanded_canvas_enabled():
            cache_key = self.idle_layer_cache_key(vector_key, frame.shape, self.current_frame)
        try:
            if cache_key is not None and self._preview_trail_layer_cache_key == cache_key:
                layers = self._preview_trail_layer_cache
            else:
                layers = self.idle_layer_cache.get(cache_key) if cache_key is not None and idle_cache_enabled else None
                if layers is None and use_gpu_raster and not static_simple_trails and not idle_cache_enabled:
                    draw_vector_trails_on_frame(
                        frame,
                        trails,
                        use_gpu=True,
                        copy=False,
                        workers=workers,
                        use_gpu_raster=True,
                    )
                    self._preview_trail_layer_cache_key = None
                    self._preview_trail_layer_cache = []
                    return frame, True
                if layers is None:
                    layers = rasterize_vector_trails_to_layers(
                        frame.shape,
                        trails,
                        workers=workers,
                        use_gpu_raster=use_gpu_raster,
                    )
                if cache_key is not None:
                    self._preview_trail_layer_cache_key = cache_key
                    self._preview_trail_layer_cache = layers
                    if idle_cache_enabled:
                        self.idle_layer_cache.put(cache_key, layers, persist=False)
            blend_overlay_layers_on_frame(frame, layers, use_gpu=use_gpu, copy=False)
            return frame, True
        except RuntimeError as exc:
            if use_gpu:
                if not getattr(self, "_gpu_preview_error_reported", False):
                    self._gpu_preview_error_reported = True
                    answer = QMessageBox.question(
                        self,
                        tr("GPU trail raster failed"),
                        tr('{v0}\n\nFall back to CPU overlay for preview?', v0=(exc)),
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                        QMessageBox.StandardButton.Yes,
                    )
                    if answer != QMessageBox.StandardButton.Yes:
                        raise
                    self.statusBar().showMessage(tr('GPU overlay disabled for preview: {v0}', v0=(exc)), 8000)
                    self.set_overlay_render_mode_cpu()
                    self.invalidate_trail_preview_cache()
                layers = rasterize_vector_trails_to_layers(frame.shape, trails, workers=workers, use_gpu_raster=False)
                blend_overlay_layers_on_frame(frame, layers, use_gpu=False, copy=False)
                return frame, True
            raise

    def preview_rasterize_geometry(
        self,
        frame: np.ndarray,
        frame_id: int,
        overlay_items: list[dict[str, Any]],
        manual_points: list[dict[str, Any]],
        video_info: dict[str, Any],
        *,
        playing: bool = False,
    ) -> tuple[np.ndarray, bool]:
        if frame is None or (not overlay_items and not manual_points):
            return frame, False
        use_gpu = self.preview_gpu_overlay_enabled()
        if not use_gpu or not (hasattr(self, "gpu_geometry_check") and self.gpu_geometry_check.isChecked()):
            return frame, False
        opts = {
            "gpu_overlay": True,
            "gpu_primitives": True,
            "show_ids": False,
            "show_confidence": False,
            "show_track_ends": self.track_ends_check.isChecked(),
            "show_hud": False,
            "show_axes": False,
            "show_camera_hud": False,
            "show_camera_markers": False,
            "marker_mode": "point" if self.point_shape_check.isChecked() else ("box" if self.box_shape_check.isChecked() else "none"),
            "box_thickness": self.box_thickness_spin.value(),
            "marker_box_styles": self.marker_box_styles(),
            "class_colors": dict(self.class_colors),
            "point_size": self.point_size_spin.value(),
            "point_fill": self.point_fill_check.isChecked(),
            "point_fill_use_id": self.point_fill_use_id_check.isChecked(),
            "point_fill_color": self.color_tuple(self.point_fill_color),
            "point_fill_alpha": self.point_fill_alpha_spin.value(),
            "id_colors": dict(self.id_color_overrides),
            "manual_id_colors": self.all_manual_id_colors(),
            "manual_points_by_frame": {int(frame_id): list(manual_points or [])},
        }
        try:
            rendered = render_display_configured_frame(
                frame,
                int(frame_id),
                {"data": list(overlay_items or [])},
                video_info,
                opts,
            )
            return rendered, True
        except RuntimeError as exc:
            if not getattr(self, "_gpu_preview_error_reported", False):
                self._gpu_preview_error_reported = True
                answer = QMessageBox.question(
                    self,
                    tr("GPU geometry overlay failed"),
                    tr('{v0}\n\nFall back to CPU overlay for preview?', v0=(exc)),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.Yes,
                )
                if answer != QMessageBox.StandardButton.Yes:
                    raise
                self.statusBar().showMessage(tr('GPU overlay disabled for preview: {v0}', v0=(exc)), 8000)
                self.set_overlay_render_mode_cpu()
            return frame, False

    @staticmethod
    def warp_camera_canvas_cpu(frame: np.ndarray, matrix: np.ndarray, canvas_size: tuple[int, int]) -> np.ndarray:
        dx, dy = map(float, matrix[:2, 2])
        if (dx.is_integer() and dy.is_integer() and matrix[2, 2] == 1.0
                and matrix[:, :2].tolist() == [[1.0, 0.0], [0.0, 1.0], [0.0, 0.0]]):
            # A translation by whole pixels needs no resampling.
            width, height = canvas_size
            src_x, src_y = max(0, -int(dx)), max(0, -int(dy))
            dst_x, dst_y = max(0, int(dx)), max(0, int(dy))
            span_w = min(frame.shape[1] - src_x, width - dst_x)
            span_h = min(frame.shape[0] - src_y, height - dst_y)
            result = np.zeros((height, width, *frame.shape[2:]), dtype=frame.dtype)
            if span_w > 0 and span_h > 0:
                result[dst_y:dst_y+span_h, dst_x:dst_x+span_w] = frame[src_y:src_y+span_h, src_x:src_x+span_w]
            return result
        return cv2.warpPerspective(frame, matrix, canvas_size, flags=cv2.INTER_LINEAR,
                                   borderMode=cv2.BORDER_CONSTANT, borderValue=(0, 0, 0))

    def warp_camera_canvas_frame(self, frame: np.ndarray, matrix: np.ndarray, canvas_size: tuple[int, int]) -> np.ndarray:
        if not (
            hasattr(self, "gpu_overlay_check")
            and self.gpu_overlay_check.isChecked()
            and hasattr(self, "gpu_canvas_warp_check")
            and self.gpu_canvas_warp_check.isChecked()
        ):
            return self.warp_camera_canvas_cpu(frame, matrix, canvas_size)
        ok, reason = self.cuda_warp_available()
        if not ok:
            answer = QMessageBox.question(
                self,
                tr("GPU warp unavailable"),
                tr('{v0}\n\nFall back to CPU warp and disable GPU overlay?', v0=(reason)),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if answer == QMessageBox.StandardButton.Yes:
                self.set_overlay_render_mode_cpu()
                return self.warp_camera_canvas_cpu(frame, matrix, canvas_size)
            raise RuntimeError(f"GPU warp requested but unavailable: {reason}")
        try:
            return warp_perspective_gpu(frame, matrix, canvas_size)
        except Exception as exc:
            answer = QMessageBox.question(
                self,
                tr("GPU warp failed"),
                tr('{v0}\n\nFall back to CPU warp and disable GPU overlay?', v0=(exc)),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if answer == QMessageBox.StandardButton.Yes:
                self.set_overlay_render_mode_cpu()
                return self.warp_camera_canvas_cpu(frame, matrix, canvas_size)
            raise RuntimeError(f"GPU warp failed: {exc}") from exc
