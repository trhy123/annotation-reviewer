from __future__ import annotations
from dataclasses import replace
from app.i18n import tr
from rendering.overlay_data_store import FrameOverlayPacket
from rendering.class_counts import count_classes
from rendering.trail_ribbon import transform_ribbons
from core.reviewer_core import safe_float, safe_int
from typing import Any
from media.video_frame_reader import OrdinalVideoCapture
from media.video_timeline import get_video_timeline
import copy
import numpy as np
import time
from media.mpv import PlaybackState
from ui.image_helpers import bgr_to_qimage


class Frame_PresenterMixin:
    def show_frame(
        self,
        frame_id: int,
        *,
        update_panels: bool = True,
        sequential_skip: bool = False,
        frame_override: np.ndarray | None = None,
        force_gl_video: bool = False,
    ) -> None:
        if getattr(self, '_installing_annotation', False):
            return
        preview = self.preview_geometry()
        previous = getattr(self, '_display_geometry_review', None)
        self._display_geometry_review = preview
        try:
            self._show_frame(frame_id, update_panels=update_panels, sequential_skip=sequential_skip,
                             frame_override=frame_override, force_gl_video=force_gl_video)
        finally:
            self._display_geometry_review = previous

    def _show_frame(self, frame_id, *, update_panels, sequential_skip, frame_override, force_gl_video):
        if self._closing:
            return
        preview = self._display_geometry_review
        camera_preview = preview is not None and preview.get('camera') is not None
        presentation_epoch = getattr(self.canvas, "presentation_epoch", 0)
        preview_frame = getattr(self, '_linear_change_preview_frame', None)
        if preview_frame is not None and preview_frame != int(frame_id):self.clear_linear_change_preview()
        if hasattr(self, "tracking_controller") and int(frame_id) != int(self.current_frame):
            self.tracking_controller.navigation()
        frame_id = self.navigation_frame(frame_id)
        if frame_override is not None:
            self.frame_cache[frame_id]=np.ascontiguousarray(frame_override)
            while len(self.frame_cache)>self.frame_cache_limit:
                self.frame_cache.popitem(last=False)
        profile_on = self.profiler_enabled()
        profile_start = time.perf_counter() if profile_on else 0.0
        profile_last = profile_start
        profile_phases: list[tuple[str, float]] = []

        def profile_mark(name: str) -> None:
            nonlocal profile_last
            if not profile_on:
                return
            now = time.perf_counter()
            profile_phases.append((name, (now - profile_last) * 1000.0))
            profile_last = now

        annotation_only = self.session.video_path is None and self.session.annotation_path is not None
        native = (
            not annotation_only
            and frame_override is None
            and self.native_playback_enabled()
            and self.mpv_available
        )
        if (frame_override is None and not native and isinstance(self.cap,OrdinalVideoCapture)
                and frame_id not in self.frame_cache
                and (frame_id != self.last_cap_frame+1 or not self.playback_is_running())
                and not sequential_skip):
            # A queued repaint of the old picture must not replace a newer
            # navigation request while its decoder result is still pending.
            if not update_panels and self.exact_paused_pending_frame not in (None,frame_id):return
            self.request_exact_paused_frame(frame_id,update_panels=update_panels,step_seek=False,
                source='ordinal-navigation',sync_native=False,
                return_state=PlaybackState.PLAYING if self.playback_is_running() else PlaybackState.PAUSED)
            return
        frame = (
            np.ascontiguousarray(frame_override)
            if frame_override is not None
            else (None if native or annotation_only else self.read_video_frame(frame_id, sequential_skip=sequential_skip))
        )
        profile_mark("read")
        self.current_frame = frame_id
        if hasattr(self,'pose_panel'):
            self.pose_panel.refresh()
            if self.region_panel.active() or self.region_panel.display.isChecked():
                self.region_panel.refresh()
        pending_index = self.video_index_pending()
        book = get_video_timeline(self.session.video_path) if pending_index else None
        if pending_index:
            self.update_index_interface()
        self.canvas.overlay_display_enabled = not pending_index or self.preview_frame_editable(book)
        if not self.canvas.overlay_display_enabled:
            self.canvas.clear_gl_overlay()
            self.canvas.local_view = None
            self.canvas.set_coordinate_transform(None)
            self.canvas.overlay_frame_id = frame_id
            if native:
                self.canvas.set_video_dimensions(int(self.session.width or 1), int(self.session.height or 1))
            elif frame is not None:
                self.canvas.set_frame_bgr(frame)
            self.set_navigation_widgets_to_frame(frame_id)
            return
        self.update_trajectory_window()
        if hasattr(self, 'browse_history'):
            self.browse_history.observe_frame(frame_id)
        if self.camera_page_active():
            self.sync_camera_motion_table_current_key(center=True)
        if self.active_manual_track_name and any(str(name) == str(self.active_manual_track_name) and frame == frame_id for name, frame, _order in self.selected_manual_keys):
            self.active_manual_frame = int(frame_id)
        if frame is not None or native or annotation_only:
            playing = self.playback_is_running() and not update_panels
            revision = int(self._annotation_revision)
            auto_snapshot_ready = (
                self.overlay_data_store.snapshot_revision() == revision
            )
            lab = getattr(getattr(self, 'inference_ui', None), 'lab', None)
            lab_active = lab is not None and lab.active()
            if lab is not None:
                lab.sync_preview_ui()
            if lab_active:
                auto_snapshot_ready = False
            manual_snapshot_ready = (
                self.overlay_data_store.manual_snapshot_revision() == revision
            )
            trail_snapshot_ready = not camera_preview and self.overlay_snapshot_layer_revision("trail") == revision
            if lab_active:
                manual_snapshot_ready = False
                trail_snapshot_ready = False
            gl_path = bool(self.opengl_overlay_requested())
            gl_video = self.opengl_video_requested() or (force_gl_video and not self.overlay_gl_disabled_for_session)
            expanded_canvas = self.camera_expanded_canvas_enabled()
            expanded_gl_video = expanded_canvas and (gl_video or self.canvas.native_video_mode)
            if profile_on and gl_path:
                jit_signature = (
                    int(revision),
                    int(frame_id),
                    bool(auto_snapshot_ready),
                    bool(manual_snapshot_ready),
                    bool(trail_snapshot_ready),
                    bool(self.trail_overlay_requested()),
                )
                if jit_signature != self._profiler_last_jit_packet_signature:
                    self._profiler_last_jit_packet_signature = jit_signature
                    self.profiler_records.append(
                        "instant packet: "
                        f"frame={int(frame_id)} "
                        f"auto_retained={int(auto_snapshot_ready)} "
                        f"manual_retained={int(manual_snapshot_ready)} "
                        f"trail_retained={int(trail_snapshot_ready)} "
                        f"trail_requested={int(self.trail_overlay_requested())}"
                    )
            if gl_path and not camera_preview and not (
                auto_snapshot_ready
                and manual_snapshot_ready
                and (trail_snapshot_ready or not self.trail_overlay_requested())
            ):
                self.schedule_overlay_snapshot_rebuild("frame display")
            elif not gl_path and not lab_active and not trail_snapshot_ready and self.trail_overlay_requested():
                self.schedule_overlay_snapshot_rebuild("Qt trail", layers=("trail",))
            current_uids = set() if gl_path else self.selected_uids_for_frame(frame_id)
            if not gl_path:
                self.canvas.set_gl_overlay_expected_frame(None)
            # CPU raster/vector paths modify the frame in place. Decoded frames
            # may come from the seek/frame cache, so never draw into that
            # shared cache entry.
            if frame is not None and not gl_path and not expanded_canvas:
                frame = np.ascontiguousarray(frame).copy()

            overlay_items: list[dict[str, Any]] = []
            dynamic_items: list[dict[str, Any]] = []
            gl_packet: FrameOverlayPacket | None = None
            if gl_path:
                overlay_items, dynamic_items = self.packet_gl_dynamic_items(
                    frame_id,
                    include_base=not auto_snapshot_ready,
                )
            else:
                rows = self.session.frame_rows(frame_id, drawable_only=True)
                overlay_items = rows.to_dict("records") if not rows.empty else []
                overlay_items = self.filter_authoritative_binding_final_items(
                    frame_id,
                    overlay_items,
                )
                frame_preview_uids = set(
                    self._manual_match_preview_uids_by_frame.get(int(frame_id), ())
                )
                if frame_preview_uids:
                    match_names_by_uid = self._manual_match_name_by_uid_cache
                    for item in overlay_items:
                        uid = str(item.get("_review_uid", ""))
                        if uid in frame_preview_uids:
                            item["_binding_candidate_preview"] = True
                            item["manual_match_status"] = "matched_preview"
                            item["manual_identity"] = match_names_by_uid.get(uid, "preview")
            hidden_track_ids = self.tracking_hidden_ids(frame_id)
            if lab_active:
                hidden_track_ids = set()
                current_uids = {r['_review_uid'] for r in lab.rows(frame_id) if r.get('_preview_key') in lab.selected_keys}
            if hidden_track_ids:
                overlay_items = [item for item in overlay_items if safe_int(item.get('track_id'), -1) not in hidden_track_ids]
                dynamic_items = [item for item in dynamic_items if safe_int(item.get('track_id'), -1) not in hidden_track_ids]
            if not gl_path and self.manual_match_preview_active:
                original_items = copy.deepcopy(
                    self.consumed_source_preview_rows_by_frame.get(int(frame_id), [])
                )
                candidate_items = copy.deepcopy(
                    self.manual_candidate_preview_rows_by_frame.get(
                        int(frame_id),
                        [],
                    )
                )
                # Originals are diagnostic context; merged results remain on top.
                overlay_items = original_items + candidate_items + overlay_items
            temporary_items = list(self.inference_preview_rows(frame_id))
            if lab_active:
                overlay_items = []
            if not gl_path:
                overlay_items.extend(temporary_items)
            trail_config = self.current_trail_render_config() if gl_path else None
            packet_trail_config = (
                trail_config
                if trail_config is not None and trail_snapshot_ready
                else None
            )
            trail_ribbons = ()
            # The same retained tracks feed both backends. Evaluate the Qt
            # endpoint attributes in arrays, without one dictionary per segment.
            use_retained_qt_trails = (not gl_path and not lab_active and
                                     trail_snapshot_ready and self.trail_overlay_requested())
            trails_in_reference = expanded_canvas and not (gl_path or lab_active)
            if gl_path or lab_active:
                trails = []
            elif use_retained_qt_trails:
                trails = []
                trail_motion = self.trail_camera_motion()
                reference_to_canvas = trail_motion.matrix(frame_id) if trail_motion is not None else None
                if trails_in_reference:
                    expanded_info = self.camera_canvas_geometry(frame_id=frame_id)
                    if expanded_info is not None:
                        reference_to_canvas = expanded_info["reference_to_canvas"]
                trail_ribbons = self.trail_overlay_store.preview_ribbons(
                    frame_id, replace(self.current_trail_render_config(), shader=True), trail_motion)
                if reference_to_canvas is not None:
                    trail_ribbons = transform_ribbons(trail_ribbons, reference_to_canvas)
            elif trails_in_reference:
                trails = self.build_reference_vector_trails(frame_id)
            else:
                trails = self.build_vector_trails(frame_id)
            packet_trails = None
            if gl_path and not lab_active and not trail_snapshot_ready and self.trail_camera_motion() is not None:
                packet_trails = self.build_vector_trails(frame_id)
            if lab_active:
                from ui.preview_tables import trails as preview_trails
                trails = preview_trails(self, lab, frame_id)
                packet_trails = trails
                self._vector_trails_frame_cache_key = (
                    'preview', lab.source.signature(), frozenset(lab.selected_keys),
                    frame_id, self.vector_trail_style_signature())
            profile_mark("build_overlay")
            axis_origin_point = self.marker_position('origin', frame_id)
            coordinate_markers = self.coordinate_marker_overlay(frame_id)
            video_info = self.session.video_info()
            annotation_size = self.session.annotation_view_size() if annotation_only else None
            if annotation_size:
                video_info['width'], video_info['height'] = annotation_size
            video_info['hud'] = self.hud_settings()
            if self.video_pts_index is not None:
                video_info['frame_pts'] = self.video_pts_index.pts
            video_info["frame_markers"] = self.frame_hud_markers()
            video_info["active_events"] = self.active_info_event_labels(frame_id)
            video_info["info_events"] = self.compact_session_events()
            video_info["event_types"] = self.event_type_map()
            manual_points = self.manual_points_by_frame.get(int(frame_id), [])
            if lab_active:
                manual_points = []
                video_info['active_events'] = []
                video_info['info_events'] = []
            camera_motion = (
                self.camera_motion_for_frame(frame_id)
                if self.camera_enabled_for_display() and self.camera_motion_hud_check.isChecked()
                else {"active": False, "dx": 0.0, "dy": 0.0}
            )
            camera_marker = (
                self.camera_marker_for_frame(frame_id)
                if self.camera_enabled_for_display() and self.camera_motion_marker_check.isChecked()
                else None
            )
            camera_canvas_matrix = None
            if expanded_canvas:
                frame, overlay_items, trails, manual_points, camera_marker, video_info, camera_canvas_matrix = self.transform_overlay_to_camera_canvas(
                    frame,
                    frame_id,
                    overlay_items,
                    trails,
                    manual_points,
                    camera_marker,
                    warp_frame=not expanded_gl_video,
                    trails_in_reference=trails_in_reference,
                    video_info=video_info,
                )
                if camera_canvas_matrix is not None:
                    if axis_origin_point is not None:
                        axis_origin_point = self.camera_canvas_transform_point(camera_canvas_matrix, *axis_origin_point)
                    coordinate_markers = [(self.camera_canvas_transform_point(camera_canvas_matrix, *point), style)
                                          for point, style in coordinate_markers]
            self.canvas.set_axis_origin_point(axis_origin_point)
            self.canvas.coordinate_markers = coordinate_markers
            if not self.camera_enabled_for_display() and preview is None:
                video_info['scale_calibration'] = self.current_display_scale_calibration()
            else:
                calibration = self.scale_calibration_for_display(self.current_display_scale_calibration(), frame_id,
                                                                 reviewed=preview is not None)
                video_info['scale_calibration'] = calibration
                if calibration is None or preview is not None:
                    from core.scale_calibration import calibration_mean_scale
                    mean = calibration_mean_scale(calibration)
                    video_info.update(scale=mean, scale_px_per_cm=mean)
                if self.camera_expanded_canvas_enabled():
                    geometry = self.camera_canvas_geometry(frame_id=frame_id)
                    if geometry is not None:
                        video_info['scale_picture_size'] = (geometry['width'], geometry['height'])
            if self.camera_enabled_for_display():
                video_info['camera_frame_status'] = self.camera_motion_for_frame(frame_id).get('camera_status')
            if camera_canvas_matrix is not None:
                from core.camera_geometry import transform_points_homography
                w, h = self.session.annotation_view_size()
                video_info['scale_content'] = transform_points_homography([[0,0],[w,0],[w,h],[0,h]], camera_canvas_matrix)
            self.canvas.set_coordinate_transform(camera_canvas_matrix)
            geometry = self.camera_canvas_geometry(frame_id=frame_id) if camera_canvas_matrix is not None else None
            self.canvas.local_view = geometry.get('local_view') if geometry else None
            if self.canvas.native_video_mode:
                source_size = (self.session.width, self.session.height)
                # Keep the committed texture in source pixels across canvas changes.
                if self.canvas.mpv_source_size != source_size:
                    self.canvas.mpv_source_size = source_size
                    self.sync_player_view_to_canvas()
            if native:
                self.canvas.set_video_dimensions(*((geometry['width'], geometry['height'])
                                                   if geometry else (self.session.width, self.session.height)))
            if annotation_only:
                source_size = annotation_size if self.session.width > 0 and self.session.height > 0 else None
                self.canvas.set_annotation_canvas((video_info['width'], video_info['height']), source_size)
            self.update_marker_preview()
            profile_mark("camera_canvas")
            # The Qt coverage layer is kept separate from decoded video. Baking
            # it into frame pixels made width depend on video zoom and left old
            # trails in the picture when switching to an OpenGL overlay.
            profile_mark("trail")
            geometry_rasterized = False
            if not gl_path and not expanded_gl_video and frame is not None and not self.canvas_rotation() and self.rectified_scale() is None:
                try:
                    frame, geometry_rasterized = self.preview_rasterize_geometry(
                        frame,
                        frame_id,
                        overlay_items,
                        manual_points,
                        video_info,
                        playing=playing,
                    )
                except Exception as exc:
                    geometry_rasterized = False
                    self.statusBar().showMessage(tr('Geometry GPU overlay failed; using vector overlay: {v0}', v0=(exc)), 6000)
            profile_mark("geometry")
            overlay_trails = [] if gl_path else trails
            overlay_manual_points = [] if gl_path else manual_points
            class_counts = (
                self.overlay_data_store.frame_class_counts(frame_id)
                if gl_path and auto_snapshot_ready
                else None
            )
            if gl_path and not auto_snapshot_ready:
                class_counts = count_classes(dynamic_items if lab_active else overlay_items)
            style = self.current_overlay_style(playing=playing)
            self.canvas.box_marker_styles = style.box_styles
            if presentation_epoch != getattr(self.canvas, "presentation_epoch", 0):
                return
            self.canvas.set_overlay(
                [] if gl_path else overlay_items,
                selected_uids=current_uids,
                trails=overlay_trails,
                trail_ribbons=trail_ribbons,
                show_ids=self.ids_check.isChecked() and ((not playing) or self.ids_while_playing_check.isChecked()),
                show_confidence=self.confidence_check.isChecked() and ((not playing) or self.confidence_while_playing_check.isChecked()),
                box_thickness=self.box_thickness_spin.value(),
                marker_mode="point" if self.point_shape_check.isChecked() else ("box" if self.box_shape_check.isChecked() else "none"),
                point_size=self.point_size_spin.value(),
                point_fill=self.point_fill_check.isChecked(),
                point_fill_use_id=self.point_fill_use_id_check.isChecked(),
                point_fill_color=self.point_fill_color,
                point_fill_alpha=self.point_fill_alpha_spin.value(),
                id_font_size=self.id_font_size_spin.value(),
                id_font_weight=self.id_font_weight_spin.value(),
                id_outline_width=self.id_outline_width_spin.value(),
                id_outline_color=self.id_outline_color,
                id_colors=self.id_color_overrides,
                manual_id_colors=self.all_manual_id_colors(),
                frame_id=frame_id,
                total_frames=self.session.max_frame,
                video_info=video_info,
                show_axes=self.axis_check.isChecked(),
                axis_settings={
                    "width": self.axis_width_spin.value(),
                    "color": self.color_tuple(self.axis_color),
                    "alpha": self.axis_alpha_spin.value(),
                    "outline_width": self.axis_outline_width_spin.value(),
                    "tick_len": self.axis_tick_len_spin.value(),
                    "tick_min_spacing": self.axis_tick_min_spacing_spin.value(),
                    "label_font_size": self.axis_label_font_spin.value(),
                    "label_color": self.color_tuple(self.axis_label_color),
                    "label_outline_width": self.axis_label_outline_spin.value(),
                },
                manual_points=overlay_manual_points,
                selected_manual_keys=set() if lab_active else self.selected_manual_keys,
                camera_motion=camera_motion,
                camera_marker=camera_marker,
                show_camera_marker=hasattr(self, "camera_motion_marker_check") and self.camera_motion_marker_check.isChecked(),
                gpu_overlay=bool(hasattr(self, "gpu_overlay_check") and self.gpu_overlay_check.isChecked()),
                geometry_rasterized=geometry_rasterized,
                class_counts=class_counts,
                text_style=style,
                request_update=not gl_path,
            )
            self.refresh_scale_bar_overlay()
            if gl_path:
                packet_generation = self.prepare_overlay_packet_generation(
                    frame_id,
                    style=style,
                    trail_config=packet_trail_config,
                )
                packet_dynamic = copy.deepcopy(dynamic_items)
                packet_manual = (
                    None
                    if manual_snapshot_ready
                    else self.packet_manual_points(frame_id)
                )
                if lab_active:
                    packet_manual = []
                packet_selected = set(self.selected_uids_for_frame(frame_id))
                packet_selected_tracks = set(int(value) for value in self.selected_track_ids)
                packet_match_colors = self.packet_match_colors(frame_id)
                if lab_active:
                    packet_selected = current_uids
                    packet_selected_tracks = set()  # Source-scoped UID selection, never numeric-ID aliases.
                    packet_match_colors = {}
                packet_image_size = annotation_size or (
                    max(1, int(self.session.width or 1)),
                    max(1, int(self.session.height or 1)),
                )
                try:
                    # Current-frame packets are usually hot-cache hits and the
                    # measured cold path is only about 1-2 ms. Building this
                    # packet before committing the video frame guarantees that
                    # one paint event sees a matching video/overlay pair.
                    # Future packets remain asynchronous below.
                    gl_packet = self.build_overlay_packet(
                        frame_id,
                        generation=packet_generation,
                        style=style,
                        trails=packet_trails,
                        trail_config=packet_trail_config,
                        manual_points=packet_manual,
                        dynamic_items=packet_dynamic,
                        use_snapshot=auto_snapshot_ready,
                        selected_uids=packet_selected,
                        selected_track_ids=packet_selected_tracks,
                        matched_uid_colors=packet_match_colors,
                        image_size=packet_image_size,
                        cache_token=(int(revision), int(packet_generation)),
                    )
                    self.overlay_packet_requested_frame = int(frame_id)
                except Exception as exc:
                    if presentation_epoch != getattr(self.canvas, "presentation_epoch", 0):
                        return
                    self.canvas.clear_gl_overlay()
                    self.statusBar().showMessage(
                        tr('Overlay packet failed at frame {v0}: {v1}', v0=(frame_id), v1=(exc)),
                        8000,
                    )
                profile_mark("packet")
                if not camera_preview:
                    self.request_overlay_packet_prefetch(
                        frame_id,
                        generation=packet_generation,
                        style=style,
                        trail_config=packet_trail_config,
                    )
            else:
                self.canvas.clear_gl_overlay()
            arrow_enabled = hasattr(self, "selection_arrow_check") and self.selection_arrow_check.isChecked()
            arrow_always = bool(
                arrow_enabled
                and hasattr(self, "selection_arrow_always_check")
                and self.selection_arrow_always_check.isChecked()
            )
            if arrow_enabled and (arrow_always or not playing):
                if lab_active:
                    selected = next((r for r in lab.rows(frame_id) if r['_preview_key'] == lab.focus_key), None)
                    target = (selected['x'],selected['y']) if selected else None
                else:
                    target = self.selection_indicator_target_for_frame(frame_id)
                if target is None:
                    self.selection_indicator_target = None
                    self._selection_indicator_frame = None
                    self.canvas.selection_arrow_target = None
                    self.canvas.selection_arrow_visible_since = None
                    self.canvas.selection_arrow_last_target = None
                else:
                    target_key = (round(float(target[0]), 3), round(float(target[1]), 3))
                    old_key = (
                        None
                        if self.selection_indicator_target is None
                        else (round(float(self.selection_indicator_target[0]), 3), round(float(self.selection_indicator_target[1]), 3))
                    )
                    if old_key != target_key or self._selection_indicator_frame != int(frame_id):
                        self.selection_indicator_started_at = time.monotonic()
                        self.canvas.selection_arrow_visible_since = None
                        self.canvas.selection_arrow_last_target = None
                    self.selection_indicator_target = target
                    self._selection_indicator_frame = int(frame_id)
                    self.canvas.selection_arrow_always = arrow_always
                    self.canvas.selection_arrow_target = self.canvas.source_to_display_float(*target)
                    self.canvas.selection_arrow_started_at = self.selection_indicator_started_at
            else:
                self.canvas.selection_arrow_target = None
                self.canvas.selection_arrow_visible_since = None
                self.canvas.selection_arrow_last_target = None
                self.canvas.selection_arrow_always = False
            if presentation_epoch != getattr(self.canvas, "presentation_epoch", 0):
                return
            if gl_path and gl_packet is not None:
                self.canvas.set_gl_overlay_frame(
                    gl_packet,
                    frame_bgr=(
                        frame
                        if gl_video
                        else None
                    ),
                    source_to_output=(
                        camera_canvas_matrix if expanded_gl_video else None
                    ),
                    output_size=(
                        (int(video_info["width"]), int(video_info["height"]))
                        if expanded_gl_video
                        else None
                    ),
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
                    presentation_epoch=presentation_epoch,
                )
            elif frame is not None:
                if gl_video or self.canvas.native_video_mode:
                    self.canvas.set_frame_bgr(
                        frame,
                        source_to_output=camera_canvas_matrix if expanded_gl_video else None,
                        output_size=(
                            (int(video_info["width"]), int(video_info["height"]))
                            if expanded_gl_video
                            else None
                        ),
                    )
                else:
                    self.canvas.set_image(bgr_to_qimage(frame))
            if frame is not None and self.canvas.native_video_mode:
                # Decoded pixels and their Qt/GL annotations own the same surface,
                # including refreshes while native playback is paused or reversed.
                self.canvas.set_exact_paused_video_active(True, request_update=False)
            profile_mark("canvas")
        if self.slider.value() != frame_id:
            self.slider.blockSignals(True)
            self.slider.setValue(frame_id)
            self.slider.blockSignals(False)
        if self.frame_spin.value() != frame_id:
            self.frame_spin.blockSignals(True)
            self.frame_spin.setValue(frame_id)
            self.frame_spin.blockSignals(False)
        if hasattr(self, "events_tab_widget"):
            self.update_info_event_focus(center=self.info_events_page_active())
        if hasattr(self, "range_edit") and self.range_should_follow_frame():
            self.set_range_to_current()
        if update_panels:
            self.update_sidebars()
            profile_mark("sidebars")
            self.restore_match_binding_fields_from_context()
        if not camera_preview and not (
            self.opengl_overlay_requested()
            and self.overlay_data_store.snapshot_revision() == int(self._annotation_revision)
            and not self.camera_expanded_canvas_enabled()
        ):
            self.schedule_vector_trail_prefetch(frame_id)
        elif hasattr(self, "trail_prefetch_timer"):
            self.cancel_vector_trail_prefetch()
        if (
            not camera_preview and self.playback_state in {PlaybackState.PAUSED, PlaybackState.EOF}
            and self.mpv_gl_pending_frame is None
        ):
            self.schedule_idle_layer_cache(frame_id)
        profile_mark("prefetch")
        if profile_on:
            self.add_profiler_record(frame_id, profile_phases, (time.perf_counter() - profile_start) * 1000.0)
        if hasattr(self, "_continuous_draw_preview_by_frame"):
            self.restore_continuous_draw_preview()
