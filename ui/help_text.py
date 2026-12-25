"""English control help shared by the assembled pages. Keys are widget attributes."""
from app.i18n import tr, bind_text, bind_item_text, bound_text, join_text
from PySide6.QtCore import Qt, QObject, QEvent
from shiboken6 import createdByPython
from PySide6.QtWidgets import (QWidget, QLayout, QLabel, QLineEdit, QComboBox, QAbstractSpinBox, QAbstractItemView, QListView,
                              QAbstractButton, QCheckBox, QGridLayout, QFormLayout,
                              QBoxLayout, QStackedWidget, QToolTip)


class ComboContentTips(QObject):
    def eventFilter(self, view, event):
        if event.type() == QEvent.Type.ToolTip:
            index = self.parent().view().indexAt(event.pos())
            text = str(index.data(Qt.ItemDataRole.DisplayRole) or '') if index.isValid() else ''
            detail = index.data(Qt.ItemDataRole.ToolTipRole) if index.isValid() else None
            if text:
                display = getattr(self.parent(), 'displayText', tr)
                title = display(text)
                detail = tr(str(detail)) if detail else ''
                if detail and detail not in {text, title}:
                    title += '\n\n' + detail
                QToolTip.showText(event.globalPos(), title, view)
            else:
                QToolTip.hideText()
            return True
        return False


def combo_content_tips(combo):
    if not hasattr(combo, '_content_tip_filter'):
        view = combo.view()
        if not isinstance(view, QAbstractItemView):
            # PySide can return a stale layout-item wrapper when a window is reopened.
            view = QListView()
            combo.setView(view)
        viewport = view.viewport()
        if not isinstance(viewport, QWidget):
            return
        combo._content_tip_filter = ComboContentTips(combo)
        viewport.installEventFilter(combo._content_tip_filter)


def input_value_tip(widget):
    """Input tips contain values only; explanations belong to labels."""
    if isinstance(widget, QComboBox):
        value = widget.currentText()
        value = widget.displayText(value) if hasattr(widget,'displayText') else value
    elif isinstance(widget, QCheckBox):
        value = tr('True' if widget.isChecked() else 'False')
    else:
        value = widget.text()
    QWidget.setToolTip(widget, str(value))


def set_help(widget, text):
    """Bind an explanation without replacing an input's current-value tooltip."""
    text=tr(text)
    if not isinstance(widget, QWidget):
        widget.setToolTip(tr(text))
        bind_item_text(widget,'toolTip',text,'setToolTip','toolTip')
        return
    widget.setProperty('helpText', text)
    bind_text(widget,'helpText',text,lambda owner,value: owner.setProperty('helpText',value),lambda owner: owner.property('helpText'))
    widget.setAccessibleDescription(tr(text))
    bind_text(widget,'accessibleDescription',text,'setAccessibleDescription','accessibleDescription')
    if widget.property('valueTooltip'):
        input_value_tip(widget)
        return
    if isinstance(widget, (QLineEdit, QComboBox, QAbstractSpinBox)):
        input_value_tip(widget)
        if not widget.property('contentTipConnected'):
            signal = widget.currentTextChanged if isinstance(widget, QComboBox) else widget.textChanged
            signal.connect(lambda *_args, field=widget: input_value_tip(field))
            widget.setProperty('contentTipConnected', True)
        if isinstance(widget, QComboBox):
            combo_content_tips(widget)
    else:
        widget.setToolTip(tr(text))


def bind_label_help(root):
    """Connect adjacent label/input groups in the existing layouts; never change geometry."""
    # Qt can replace private popup and status-bar spacers without notifying
    # Python. Only walk the layouts where the application placed labels.
    layouts = {owner: layout for layout in root.findChildren(QLayout)
               if createdByPython(layout) and isinstance(owner := layout.parent(), QWidget)}
    def descriptions(widget):
        if not isinstance(widget, QWidget):
            return []
        if isinstance(widget, (QLineEdit, QComboBox, QAbstractSpinBox)):
            return [bound_text(widget,'helpText',widget.property('helpText') or '')]
        if isinstance(widget, QStackedWidget):
            return [value for index in range(widget.count())
                    for value in descriptions(widget.widget(index))]
        layout = layouts.get(widget)
        if layout is not None:
            return [value for index in range(layout.count())
                    for value in descriptions(layout.itemAt(index).widget())]
        return []

    def connect_row(items):
        label = None
        collected = []
        def finish():
            if label is not None and collected:
                current = bound_text(label,'helpText',label.property('helpText') or '')
                values = list(dict.fromkeys([value for value in [current, *collected] if value]))
                set_help(label, join_text('\n\n',values))
        for widget in items:
            if isinstance(widget, (QLabel, QAbstractButton)):
                finish()
                label = widget if isinstance(widget, (QLabel, QCheckBox)) else None
                collected = []
            else:
                collected.extend(descriptions(widget))
        finish()

    def visit(layout):
        if isinstance(layout, QGridLayout):
            rows = {}
            for index in range(layout.count()):
                row, col, _, _ = layout.getItemPosition(index)
                rows.setdefault(row, []).append((col, layout.itemAt(index).widget()))
            for row in rows.values():
                connect_row([widget for _, widget in sorted(row, key=lambda item: item[0])])
        elif isinstance(layout, QFormLayout):
            for row in range(layout.rowCount()):
                label = layout.itemAt(row, QFormLayout.ItemRole.LabelRole)
                field = layout.itemAt(row, QFormLayout.ItemRole.FieldRole)
                if label and field:
                    connect_row([label.widget(), field.widget()])
        elif isinstance(layout, QBoxLayout):
            connect_row([layout.itemAt(index).widget() for index in range(layout.count())])
        for index in range(layout.count()):
            item = layout.itemAt(index)
            if item.layout():
                visit(item.layout())
    for widget in [root, *root.findChildren(QWidget)]:
        if isinstance(widget, QComboBox):
            combo_content_tips(widget)
        layout = layouts.get(widget)
        if layout is not None:
            visit(layout)

WINDOW_HELP = {
    'track_labels_check': 'Show identity labels beside displayed annotations.',
    'decoder_device_apply': 'Apply the decoder settings to the current video.',
    'indexes_btn': 'Inspect and rebuild the source video frame and timestamp indexes.',
    'decoder_advanced_button': 'Expand or collapse advanced decoder settings.',
    'edit_sync_fields_btn': 'Choose the bout-list fields synchronized with annotation metadata.',
    'edit_review_fields_btn': 'Choose the bout-list fields shown for review.',
    'language_browse_btn': 'Load an external interface language catalogue.',
    'history_pending_btn': 'Review changes that have not yet been saved to the project.',
    'clear_class_btn': 'Clear the requested class change without modifying annotations.',
    'merge_target_label_btn': 'Select the identity entered in the merge target field.',
    'merge_source_label_btn': 'Select the identity entered in the merge source field.',
    'clear_change_id_btn': 'Clear the requested replacement identity.',
    'axis_vectors_check': 'Show the placed +X and +Y arrows outside the Markers tab.',
    'scale_guide_btn': 'Locate intervals and angles to check or preview where an additional measured bar could help.',
    'index_retry_btn': 'Retry building the source picture timestamp index after an indexing error.',
    'seg_first_btn': 'Seek to the first frame of the selected continuous ID segment. Shortcut: [.',
    'seg_last_btn': 'Seek to the last frame of the selected continuous ID segment. Shortcut: ].',
    'prev_segment_select_btn': 'Select the preceding continuous segment of this ID.',
    'next_segment_select_btn': 'Select the following continuous segment of this ID.',
    'next_gap_btn': 'Seek to the next missing interval of the selected ID; inspect both bounding frames before interpolation.',
    'manual_seg_first_btn': 'Seek to the first frame of the selected manual trajectory segment.',
    'manual_seg_last_btn': 'Seek to the last frame of the selected manual trajectory segment.',
    'manual_prev_segment_select_btn': 'Select the previous manual trajectory segment.',
    'manual_next_segment_select_btn': 'Select the next manual trajectory segment.',
    'manual_binding_bands_always_check': 'Keep manual binding range bands visible outside the matching page.',
    'manual_show_matches_check': 'Include matched automatic source rows in the manual trajectory table.',
    'ids_check': 'Show object ID labels on annotations.',
    'ids_while_playing_check': 'Show ID labels during playback when IDs are enabled.',
    'confidence_check': 'Show available detection confidence beside annotations. This is not the Tracking template score.',
    'confidence_while_playing_check': 'Keep confidence labels visible during playback when confidence display is enabled.',
    'box_thickness_spin': 'Annotation outline width in display pixels. This does not change stored box geometry.',
    'box_shape_check': 'Draw annotations as rectangular boxes.',
    'point_shape_check': 'Draw annotation centers as point markers; stored boxes remain unchanged.',
    'point_size_spin': 'Diameter of displayed point markers in pixels.',
    'point_fill_check': 'Fill the inside of point markers.',
    'point_fill_use_id_check': 'Use each object ID color for point fill instead of the unique fill color.',
    'point_fill_color_btn': 'Choose the common point fill color used when Fill ID colors is off.',
    'point_fill_alpha_spin': 'Point fill opacity: 0 is transparent and 255 is opaque.',
    'id_font_size_spin': 'Size of the displayed ID text.',
    'id_font_weight_spin': 'ID text weight from thin to bold; larger values are heavier.',
    'id_outline_width_spin': 'Width of the outline around ID text; 0 disables the outline.',
    'id_outline_color_btn': 'Choose the outline color around ID text for contrast.',
    'change_id_color_btn': 'Choose a display color for the selected ID.',
    'assign_colors_btn': 'Assign display colors to IDs using the current excluded-color settings.',
    'avoid_colors_check': 'Exclude colors listed below when assigning ID colors.',
    'avoid_colors_edit': 'Colors to avoid during ID color assignment. Enter hexadecimal colors or RGB triples, separated by semicolons.',
    'pick_avoid_color_btn': 'Click the video to sample a background color to exclude from ID colors.',
    'axis_check': 'Display coordinate axes. The axes are a visual reference and do not rewrite annotation coordinates.',
    'axis_width_spin': 'Width of the displayed axis lines.',
    'axis_color_btn': 'Choose the axis line color.',
    'axis_outline_width_spin': 'Outline width around the axis lines.',
    'axis_alpha_spin': 'Axis opacity: 0 is transparent and 255 is opaque.',
    'axis_tick_len_spin': 'Length of axis tick marks in display pixels.',
    'axis_tick_min_spacing_spin': 'Minimum screen spacing between neighboring axis ticks; larger values reduce tick density.',
    'axis_label_font_spin': 'Font size of axis tick labels.',
    'axis_label_color_btn': 'Choose the axis tick text color.',
    'axis_label_outline_spin': 'Outline width around axis tick text.',
    'metric_grid_check': 'Show a metric grid using the current spatial calibration.',
    'metric_grid_color_btn': 'Choose the metric grid line color.',
    'metric_grid_width_spin': 'Width of metric grid lines in display pixels.',
    'metric_grid_opacity_spin': 'Opacity percentage, not Qt alpha: 0% is transparent, 100% is opaque. 80 means 80% opacity (Qt alpha 204/255). Use 75-90% for visible grid lines.',
    'metric_grid_style_combo': 'Choose solid, dashed, dotted or dash-dot grid lines.',
    'metric_grid_size_spin': 'Grid cell spacing in centimeters. Requires a valid spatial scale.',
    'metric_grid_outline_spin': 'Outline width around metric grid lines.',
    'pick_all_check': 'Show hover feedback across the full available range instead of limiting it to the before/after frame counts. Clicks also require the hovered point to be on a visible connected trail.',
    'decoder_backend_combo': 'Choose the frame decoding backend. This is separate from the overlay renderer and model inference device.',
    'decoder_hwaccel_combo': 'Hardware video decode request. None uses software decoding; Auto delegates to FFmpeg. Explicit choices are preserved and require support from the runtime and driver. This does not enable GPU template matching.',
    'decoder_codec_combo': 'Video decoder preference. Auto uses the input codec and available decoder.',
    'decoder_threads_spin': 'CPU decoding thread count. More threads may not improve small or hardware-decoded streams.',
    'decoder_ffmpeg_edit': 'Path to the FFmpeg executable used by decoding and export. Relative paths are resolved from the application configuration.',
    'decoder_ffprobe_edit': 'Path to FFprobe for video metadata and picture timestamp indexing.',
    'decoder_ffmpeg_browse_btn': 'Select the FFmpeg executable.',
    'decoder_ffprobe_browse_btn': 'Select the FFprobe executable.',
    'decoder_seek_combo': 'Choose the decoder seek strategy. Annotation frame identities remain decoded-picture ordinals.',
    'render_mode_combo': 'Choose the playback surface. mpv_gl renders video through libmpv; annotation overlay settings are selected separately.',
    'libmpv_path_edit': 'Path to the libmpv shared library used by mpv_gl playback.',
    'libmpv_path_browse_btn': 'Select the libmpv shared library.',
    'overlay_export_backend_combo': 'Read-only export renderer status. Export follows Preview backend; Qt raster uses QPainter without an OpenGL context.',
    'overlay_gpu_geometry_check': 'Allow the GPU overlay backend to draw box and point geometry.',
    'overlay_gpu_text_check': 'Allow the GPU overlay backend to use cached text sprites for labels.',
    'overlay_gpu_trail_check': 'Allow the GPU overlay backend to draw trajectory trails.',
    'gpu_overlay_check': 'Enable the configured GPU overlay path where supported. Video decoding and model inference are separate settings.',
    'ui_window_width_spin': 'Saved initial main-window width in pixels. Use Sync to copy the current geometry.',
    'ui_window_height_spin': 'Saved initial main-window height in pixels. Use Sync to copy the current geometry.',
    'ui_right_width_spin': 'Saved right-panel width in pixels.',
    'ui_info_height_spin': 'Saved height of the upper-right information area in pixels.',
    'default_boutlist_edit': 'Default bout-list CSV opened by the corresponding Open action.',
    'auto_open_video_check': 'When opening a video, look for its corresponding annotation file. When opening an annotation file, look for its source video using recorded metadata, the bout list, or matching filenames. Multiple matches require a choice; automatic opening does not recurse.',
    'selection_arrow_check': 'Show an arrow pointing to the selected annotation.',
    'selection_arrow_always_check': 'Keep the selection arrow visible instead of limiting it to transient selection feedback.',
    'recovery_enabled_check': 'Write recovery snapshots of the current session. Recovery snapshots do not replace Save as.',
    'recovery_dir_edit': 'Folder used for session recovery snapshots.',
    'recovery_dir_browse_btn': 'Choose the recovery snapshot folder.',
    'idle_layer_cache_check': 'Build display-layer caches while idle to reduce repeated rendering work.',
    'overlay_cache_dir_edit': 'Folder for disposable overlay layer caches.',
    'overlay_cache_dir_browse_btn': 'Choose the overlay cache folder.',
    'idle_layer_cache_frames_spin': 'Number of nearby frames to prepare in each idle layer cache batch.',
    'idle_layer_cache_mb_spin': 'Disk cache budget in megabytes. Cached layers are disposable; annotation data is not stored here.',
    'clear_layer_cache_btn': 'Remove disposable cached display layers; annotation rows are retained.',
    'default_boutlist_browse_btn': 'Select the default bout-list CSV.',
    'sync_ui_geometry_btn': 'Copy the current window and panel dimensions into the geometry fields.',
    'save_display_settings_btn': 'Save application defaults in settings.ini. Use Save or Save as to keep display styles in the annotation database.',
    'history_undo_btn': 'Undo the selected History action or the most recent committed operation.',
    'history_redo_btn': 'Redo an undone History operation.',
    'id_edit': 'IDs affected by the Edit operation. Separate IDs with commas; All IDs overrides this field.',
    'all_ids_check': 'Apply supported Edit operations to all IDs rather than the ID field. Review the range before a bulk operation.',
    'range_edit': 'Inclusive frame ranges, for example 100-150,200-220. All frames overrides this field; position drawing acts on the current frame.',
    'all_frames_check': 'Use all available frames for supported operations. In Trajectory this selects the whole chosen ID.',
    'up_btn': 'Move the requested edit position upward by the current adjustment step.',
    'down_btn': 'Move the requested edit position downward by the current adjustment step.',
    'left_btn': 'Move the requested edit position left by the current adjustment step.',
    'right_btn': 'Move the requested edit position right by the current adjustment step.',
    'x_edit': 'Requested box center X in source-image pixels. Leave blank to preserve an unspecified coordinate.',
    'y_edit': 'Requested box center Y in source-image pixels. Leave blank to preserve an unspecified coordinate.',
    'w_edit': 'Requested box width in source-image pixels.',
    'h_edit': 'Requested box height in source-image pixels.',
    'clear_xywh_btn': 'Clear the requested position and size fields.',
    'edit_link_selection_check': 'Link Edit identity and range fields to explicit annotation/table selection.',
    'change_xy_check': 'Change box center only, preserving the box size.',
    'change_wh_check': 'Change box dimensions while preserving the center.',
    'change_xywh_check': 'Change both box center and dimensions.',
    'change_draw_check': 'Draw a replacement box on the video.',
    'change_mode_combo': 'Choose which position components to edit: center, dimensions, all components, or a drawn rectangle.',
    'change_continuous_check': 'Keep position editing active across marks. Pending steps have local Undo; committing creates one History operation. Changing this checkbox exits the current edit mode.',
    'change_next_frame_check': 'After an intermediate Continuous position mark, advance one frame in the main playback direction. Apply and Enter commit without advancing.',
    'add_draw_check': 'Create a box by dragging its rectangle on the video.',
    'delete_btn': 'Delete annotations in the requested ID and inclusive frame scope, subject to the confirmation policy.',
    'class_btn': 'Apply the selected class to annotations in the current Edit scope.',
    'choose_range_mode_combo': 'Choose how the selection rectangle tests annotation boxes, such as center inclusion.',
    'choose_range_add_check': 'Add matches to the current selection. Hold Shift while drawing a rectangle to subtract matches.',
    'choose_range_over_time_check': 'Search the frozen ID and frame scope captured when Select is pressed. With All IDs off, specified identities restrict the search. A true Range interval restricts frames unless All frames is on; a single-frame Range leaves time unrestricted. Accumulate retains this initial scope. Enable All IDs to find replacement identities at the same position.',
    'id_interpolate_between_check': 'Fill eligible missing frames between merged ID segments by interpolation. Inspect endpoints for identity and position continuity.',
    'id_source_clear_btn': 'Clear the source ID field while retaining the target ID.',
    'id_pair_select_btn': 'Select the target and source IDs to inspect their ranges and overlap.',
    'id_pair_clear_btn': 'Clear both target and source ID fields.',
    'merge_target_edit': 'ID that will remain after the merge.',
    'merge_source_edit': 'Source IDs to merge into the target ID within the current range. M adds the selected ID; N removes it when it exists at the current frame. Double-click opens a compact ID list; Delete there removes entries from Source only. The text box keeps normal copy/paste.',
    'merge_btn': 'Merge source IDs into the target ID in the requested scope. This is an identity edit, not Match trajectory fusion.',
    'split_new_id_edit': 'Destination ID for changing identity. An empty field lets the operation allocate an available ID.',
    'change_id_btn': 'Change identity over the entire source trajectory rather than only the current interval.',
    'use_a_btn': 'Capture the shared multi-frame Range with one ID and All frames off. Otherwise set A from the current frame or selected box.',
    'use_b_btn': 'Capture the shared multi-frame Range with one ID and All frames off. Otherwise set B from the current frame or selected box.',
    'interpolate_btn': 'With incomplete frame endpoints and one shared automatic ID, fill all bounded gaps of that ID, independently of Range. With both frames supplied, interpolate the specified interval. Existing observations remain unchanged when filling gaps; synthesized positions are estimates.',
    'use_swap_a_btn': 'Store the current frame and any available IDs as the beginning boundary. Missing fields may be completed later; Swap validates the completed interval.',
    'use_swap_b_btn': 'Store the current frame and any available IDs as the ending boundary. Missing fields may be completed later; Swap validates the completed interval.',
    'swap_btn': 'Exchange the two specified IDs, or apply the high-confidence result identity corrections from Position preview. Uncertain frames remain unchanged.',
    'scale_cancel_btn': 'Cancel all uncommitted Scale edits.',
    'scale_draw_btn': 'Draw a custom measurement rectangle on the video.',
    'scale_metric_btn': 'Use the selected bar as measured length evidence.',
    'scale_direction_btn': 'Use the selected bar as direction evidence for angle constraints.',
    'scale_enable_btn': 'Include the selected bars in fitting.',
    'scale_disable_btn': 'Exclude the selected bars from fitting and keep their observations.',
    'scale_locate_btn': 'Jump to the selected tick’s known source or reference frame.',
    'scale_add_point_btn': 'Insert a tick into the selected bar.',
    'scale_intervals_btn': 'Set the spacing between ticks on the selected bar to a common measured length.',
    'scale_add_angle_btn': 'Add a measured angle between two bars.',
    'scale_clear_constraint_btn': 'Clear the selected length or angle constraint.',
    'review_scale_btn': 'Review the active Scale, preview a candidate and locate its evidence.',
    'point_scale_edit': 'Spatial scale specification. Use a known physical distance to calibrate image pixels.',
    'add_scale_bar_btn': 'Draw a scale bar between two image points with a known physical separation.',
    'pin_scale_bar_btn': 'Fix the single scale bar to the expanded canvas using its reference frame. '
                         'For a bar without a reference frame, use the current frame. Click Apply to commit.',
    'apply_point_scale_btn': 'Apply the current calibration changes.',
    'info_event_type_combo': 'Type of information event to record; the selected type applies to a new event.',
    'info_event_start_btn': 'Set the selected information event start to the current frame.',
    'info_event_end_btn': 'Set the selected information event end to the current frame.',
    'info_event_delete_btn': 'Delete the selected information event.',
    'inference_model_browse_btn': 'Select model weights for new inference.',
    'inference_batch_btn': 'Open batch inference input and output settings.',
    'inference_start_btn': 'Start the selected inference mode using the current applied model and postprocess settings.',
    'inference_pause_btn': 'Pause or resume the external inference worker at its next safe boundary.',
    'inference_stop_btn': 'Request inference cancellation. Partial caches retain only complete committed frames.',
    'inference_training_btn': 'Inspect model architecture, class names and available training metadata.',
    'inference_keypoints_btn': 'Define keypoint roles and display names for new runs with this model.',
    'inference_yolo_conf': 'Low model confidence threshold for retained observations. Lower values can help recovery but increase noise and cache size.',
    'inference_main_conf': 'Main confidence threshold used by postprocessing; low-confidence observations remain candidates only where recovery rules permit.',
    'inference_yolo_iou': 'IoU threshold for model non-maximum suppression when NMS is available and enabled.',
    'inference_yolo_imgsz': 'Inference image size in pixels, rounded to the model stride. Larger sizes cost more time and memory.',
    'inference_yolo_max_det': 'Maximum detections retained per picture. Too low a value can truncate crowded scenes.',
    'inference_yolo_nms': 'Auto follows the model default. Explicit On/Off is available only when supported by the model/runtime.',
    'unit_name_apply_btn': 'Apply the unit name to the current annotation.',
    'unit_name_sync_btn': 'Compare the unit name with the mapped Boutlist field and confirm any update.',
    'match_video_reference_edit': 'Enter a video frame number or a Frame marker reference such as ${capture_frame}.',
    'match_trk_capture_spin': 'Tracker calibration reference. Blank means unset; fractional and out-of-range references are allowed. Changing video Capture updates it to preserve alignment.',
    'match_trk_first_spin': 'First source frame represented in the imported manual trajectory.',
    'match_trk_last_spin': 'Last source frame represented in the imported manual trajectory.',
    'match_trk_fps_spin': 'Frame rate of the imported manual trajectory for time-to-frame conversion.',
    'match_trk_reverse_check': 'Interpret the manual source frame order in reverse when aligning it to the video.',
    'match_shift_spin': 'Additional temporal offset applied to the manual trajectory in video frames.',
    'match_dx_spin': 'Horizontal translation of imported manual positions in video pixels.',
    'match_dy_spin': 'Vertical translation of imported manual positions in video pixels.',
    'match_reprepare_btn': 'Estimate manual-track alignment again using current reference metadata.',
    'match_apply_offset_btn': 'Rebuild the manual point preview with the current frame and XY offsets.',
    'match_run_btn': 'Compute candidate correspondences between the aligned manual trajectory and automatic IDs.',
    'match_confirm_btn': 'Finalize the selected manual trajectory after reviewing its binding decisions.',
    'match_reopen_btn': 'Reopen the finalized manual trajectory for further review.',
    'match_finalize_track_combo': 'Manual trajectory to review, bind or finalize.',
    'match_sync_from_boutlist_btn': 'Load matching reference metadata from the linked bout-list record.',
    'match_sync_to_boutlist_btn': 'Save matching reference metadata to the linked bout-list record.',
    'match_bind_ids_edit': 'Manual track names and automatic IDs involved in the action. Binding-table selection supplies the exact identities and frame union of the selected rows.',
    'match_bind_range_edit': 'Inclusive frame ranges affected by binding actions.',
    'bind_frame_btn': 'Confirm the selected manual-to-automatic binding in the requested range.',
    'reject_manual_btn': 'Reject the chosen correspondence in this range. Confirmed bindings are removed; this does not confirm manual-only positions.',
    'unbind_manual_btn': 'For confirmed rows, remove the binding and restore its source for review. For unconfirmed candidates or manual-only rows with valid manual geometry, confirm a manual-only result. True gaps without geometry stay blank.',
    'ignore_manual_btn': 'Exclude this manual range from review/merge. When all requested frames are ignored, Restore removes that exclusion without confirming candidates.',
    'match_position_source_combo': 'Detected uses the automatic center, Manual uses the aligned manual point, and Mix uses their midpoint. Selecting a policy updates selected Binding segments; check their frame scope first.',
    'match_transition_frames_spin': 'Number of frames used to blend a supported transition between geometry sources. Longer transitions soften jumps but alter more positions.',
    'match_link_selection_check': 'Link Match ID and range fields to the current binding/table selection.',
    'camera_motion_enable_check': 'Apply camera-motion compensation to display and supported coordinate operations. Stored source-image box coordinates are retained.',
    'camera_motion_hud_check': 'Show camera compensation status and interpolated motion information on the video. This is the same switch as Display > HUD > Camera.',
    'camera_motion_marker_check': 'Checked shows anchor points and + marks on all pages. Half checked shows points on all pages and + marks only in Camera. Unchecked shows only + marks in Camera.',
    'camera_anchor_count_combo': 'Number of anchors used by the camera motion model; additional independent anchors support richer transforms.',
    'camera_active_anchor_combo': 'Camera anchor affected by manual placement, locking or automatic tracking.',
    'camera_anchor_lock_check': 'Lock the selected camera anchor against unintended interactive movement.',
    'camera_motion_add_frame_btn': 'Add a camera keyframe at the current picture.',
    'camera_motion_clear_frame_btn': 'Delete the selected camera keyframe.',
    'camera_motion_clear_all_btn': 'Clear the camera-motion keyframes after confirmation.',
    'camera_motion_auto_btn': 'Estimate camera motion using the available frames and anchor configuration.',
    'file_video_edit': 'Current video source path.',
    'file_annotation_edit': 'Current annotation database path. Legacy CSV can also be imported. Saving to a new file does not change the video source.',
    'file_annotation_info_label': 'Counts describe the selected saved annotation file. Pending edits and embedded raw detections are excluded. Statistics are read when the File page is shown and refreshed after the disk file changes.',
    'file_import_edit': 'Read-only external annotation source.',
    'file_demo_edit': 'Preview/demo video source path when configured.',
    'export_btn': 'Confirm time range, picture range and encoding in a non-modal Export settings window, then select the output video file.',
    'hud_items_button': 'Choose which overlays appear in Display and edit their text templates.',
    'ai_btn': 'Ask a model about the current project. Review proposed actions before applying them.',
    'mcp_enable_check': 'Start local access. Save Others to remember the setting. Use Details to start a temporary session.',
    'mcp_btn': 'Manage access for local Python and MCP clients. Sessions start read-only by default.',
    'script_btn': 'Export a standalone Python analysis or import a Script package to compare annotation changes.',
    'profiler_clear_btn': 'Clear accumulated runtime profiling samples.',
    'profiler_copy_btn': 'Copy the profiling report to the clipboard.',
    'slider': 'Click or drag the upper track to seek by decoded-picture number. Below it, click a visible band or marker; distant blank space does not seek. Snapping expands for isolated targets and shrinks near competing targets. Hover shows the target and, when enabled, a video-only thumbnail. Alt+Left/Right browses previous/next positions; Shift+Left/Right steps 5 seconds. Browse positions with Backspace or mouse Back/Forward; add Ctrl to restore selections and their frame.',
    'frame_spin': 'One-based decoded-picture number. Enter a value to seek to that picture.',
    'frame_goto_btn': 'Seek to the picture number in the frame field.',
    'close_bout_btn': 'Close the current bout/session, handling pending unsaved work through the normal close workflow.',
    'first_btn': 'Seek to the first picture (,).',
    'prev_btn': 'Pause and step backward by one picture.',
    'play_btn': 'Start or pause playback.',
    'next_btn': 'Pause and step forward by one picture.',
    'last_btn': 'Seek to the last available picture (.).',
    'loop_check': 'Repeat playback at the end of the active range.',
    'reverse_play_check': 'Play pictures in reverse order. Tracking direction uses its own Reverse control.',
    'speed_combo': 'Playback speed multiplier. Automatic Tracking uses this as its maximum displayed frame rate, not as a guaranteed processing speed.',
    'zoom_out_btn': 'Zoom the video view out without changing annotation coordinates.',
    'zoom_in_btn': 'Zoom the video view in without changing annotation coordinates.',
    'zoom_reset_btn': 'Reset video zoom and pan.',
    'canvas_angle_spin': 'Rotate the fixed canvas clockwise for display. Source pixels and measurement axes stay unchanged.',
    'time_review_btn': 'Review video timing and track coverage in the analysis window.',
    'open_files_btn': 'Choose an input action: bout list, video, annotations or manual trajectory.',
    'save_current_btn': 'Save changes to the current SQLite file (Ctrl+S). When target-segment output is checked, reviewed annotations are limited to Start–End inclusively. Imported CSV annotations first need a SQLite destination.',
    'save_btn': 'Save as a new SQLite project, export legacy CSV, or export a registered metric CSV (Ctrl+Shift+S). Registered output records the Scale evidence and row validity. CSV export keeps the current working file.',
}

TRACKING_HELP = {
    'track_id': 'Non-negative integer target ID. Leave blank to allocate an unused ID on Start or explicit confirmation. Canceling the setup leaves it blank. An existing ID requires confirmation before reuse.',
    'confirm_id': 'Confirm the typed target ID. Reusing an existing identity does not by itself authorize overwriting occupied frames.',
    'new_id': 'Allocate an available target ID for a new trajectory.',
    'class_name': 'Class label for newly added Tracking annotations.',
    'box_mode': 'Manual tracking: Fixed box uses Box W/H; Previous box reuses the preceding annotation dimensions in the tracking direction. Manual corrections in Auto use the current template dimensions.',
    'manual_width': 'Manual seed box width in source-image pixels. Auto and its manual corrections use the template area dimensions. Assist may refine the seed box.',
    'manual_height': 'Manual seed box height in source-image pixels. Auto and its manual corrections use the template area dimensions.',
    'show_trail': 'Show the selected target trail using Display / Trail before settings, including pending points.',
    'edit_template': 'Pause Auto and drag or resize the template rectangle on the video. Releasing the mouse samples this area on the current frame; pending points and other templates remain.',
    'edit_search': 'Pause Auto and move or resize the search rectangle. The template reference follows with the offset recorded at the latest template capture. This does not rewrite annotation points or template pixels. The template must fit inside the search region; larger searches cost more.',
    'search_mode': 'Predict extrapolates recent motion; Follow centers on the previous match; Fixed holds a source-image region; Cursor uses the mouse position.',
    'threshold': 'Minimum best match Score in percent. Both Score and Margin must reach their thresholds to accept a normal match.',
    'margin': 'Minimum difference between the best and competing location scores, in percentage points. A high score alone may be ambiguous.',
    'stop_mode': 'Poor match pauses on a failed acceptance test. No match pauses only when no candidate is available. Never continues searching, but does not turn failed candidates into accepted measurements.',
    'remove_template': 'Remove the selected reference templates from this session; existing annotation points are retained.',
    'only_templates': 'Enable selected templates and disable the others without deleting them.',
    'enable_templates': 'Enable all stored templates for matching. More enabled templates increase work per frame.',
    'luminance_weight': 'Relative weight of luminance correlation. Enabled weights are normalized; they need not sum to 100.',
    'gradient_weight': 'Relative weight of image-gradient similarity, emphasizing local structure.',
    'color_weight': 'Relative weight of color similarity.',
    'edge_weight': 'Relative weight of edge-map similarity.',
    'motion_weight': 'Relative weight of proximity to the predicted motion center.',
    'rotation_search': 'Search additional rotated template variants within Rotate range. This increases matching work.',
    'scale_search': 'Search additional scaled template variants within Scale range. This increases matching work.',
    'rotation_range': 'Maximum template rotation in either direction, in degrees. Rotation search starts enabled at 90 degrees. The maximum is 180, covering all orientations. A wider range increases matching work.',
    'scale_range': 'Maximum template size change in either direction, in percent, when scale search is enabled.',
}

TRAJECTORY_HELP = {
    'tool': 'Edit controls curve shape; Draw replaces the path with a stroke; Smooth suppresses jitter; Redistribute changes progress along the path; Transform moves/scales/rotates the selected segment.',
    'curve_start': 'Endpoint A, as an inclusive one-based picture number. May be later than B. Blank endpoints require the current-frame window or All frames before Preview.',
    'curve_end': 'Endpoint B, as an inclusive one-based picture number. May be earlier than A.',
    'edit_curve': 'Start a preview for the selected ID and range. Parameter changes update an active preview; Apply commits and Discard cancels.',
    'apply_curve': 'Commit the complete trajectory preview as one History operation. Before applying, Ctrl+Z undoes individual preview steps.',
    'curve_mode': 'Bezier provides tangent handles; Polyline joins controls with straight segments. Frame order is preserved when assigning points.',
    'anchors': 'Select an editable trajectory control by its associated frame.',
    'remove_anchor': 'Remove the selected interior control. Bezier reconnects its neighbours using the retained outer tangents, without using the removed control position. Polyline retains straight connections. Frame records and protected endpoints are retained.',
    'kind': 'Corner allows independent tangent handles. Smooth aligns the handles at the selected control.',
    'lock': 'Protect the selected anchor position while editing or fitting the trajectory.',
    'smooth_window': 'Local window length in frames for window-based smoothing. Larger windows suppress more detail.',
    'smooth_order': 'Polynomial order for Savitzky-Golay fitting; it must fit within the effective window.',
    'translate_x': 'Horizontal displacement of the selected trajectory, in source-image pixels, applied after scale and rotation.',
    'translate_y': 'Vertical displacement of the selected trajectory, in source-image pixels, applied after scale and rotation.',
    'center_x': 'X coordinate of the scale/rotation pivot in source-image pixels.',
    'center_y': 'Y coordinate of the scale/rotation pivot in source-image pixels.',
    'transform_scale': 'Scale about the pivot: 100% leaves positions unchanged; 200% doubles their distances from the pivot.',
    'transform_rotation': 'Rotation about the pivot in degrees. Positive values rotate counterclockwise on the image.',
    'reset_transform': 'Reset transform parameters to no displacement, 100% scale and zero rotation for the active preview.',
    'draw_endpoints': 'Retain the original segment endpoints when replacing its path with a mouse stroke.',
    'draw_tolerance': 'Tolerance for selecting editable controls after drawing, in source-image pixels. Larger values produce fewer controls; the recorded stroke and resampled frame positions are not simplified.',
    'redistribute_preset': 'Uniform speed equalizes arc distance per frame. Constant acceleration changes tangential speed linearly. Ease ramps endpoint speeds. Curvature-aware slows progress near bends.',
}

# Both trail directions expose the same controls; wording states the direction explicitly.
for prefix, direction in [('before', 'preceding'), ('after', 'following')]:
    for suffix, text in {
        'style_edit': 'Line style for the {d} trail; supports the listed solid/dash/dot and wavy patterns.',
        'apply_color_all_check': 'Use the selected unique colors for every {d} trail instead of per-ID colors.',
        'start_color_btn': 'Color at the end of the {d} trail nearest the current frame.',
        'end_color_btn': 'Color at the far end of the {d} trail.',
        'start_alpha_spin': 'Opacity near the current frame for the {d} trail: 0 transparent, 255 opaque.',
        'end_alpha_spin': 'Opacity at the far end of the {d} trail: 0 transparent, 255 opaque.',
        'trail_frames_spin': 'Number of {d} frames displayed for the selected ID trail.',
        'trail_frames_all_check': 'Display all available {d} trajectory frames instead of the numeric limit.',
        'trail_simple_check': 'Use a uniform-color {d} trail instead of the age gradient.',
        'persistent_trail_edit': 'IDs whose {d} trails remain visible even when they are not selected.',
        'all_trail_btn': 'Pin {d} trails for all IDs.',
        'pin_trail_btn': 'Keep {d} trails visible for the selected IDs.',
        'clear_trail_btn': 'Remove selected IDs from the pinned {d} trail list.',
        'far_hsv_s_edit': 'Saturation adjustment at the far end of the {d} trail, relative to the ID color.',
        'far_hsv_v_edit': 'Brightness adjustment at the far end of the {d} trail, relative to the ID color.',
    }.items(): WINDOW_HELP[prefix+'_'+suffix] = text.format(d=direction)
    WINDOW_HELP['trail_'+prefix+'_check'] = 'Enable the '+direction+' trail using this group\'s style, color and length settings.'


def apply_help(owner, descriptions):
    for name, text in descriptions.items():
        widget = getattr(owner, name, None)
        if isinstance(widget, QWidget):
            # Keep detailed existing help, including parameter-specific limits.
            old = str(widget.property('helpText') or widget.toolTip() or '')
            value = widget.currentText() if hasattr(widget, 'currentText') else widget.text() if hasattr(widget, 'text') else ''
            if not old or old == value:
                set_help(widget, text)


def install_window_help(window):
    apply_help(window, WINDOW_HELP)
    apply_help(window.tracking_controller.panel, TRACKING_HELP)
    apply_help(window.trajectory_panel, TRAJECTORY_HELP)
    for fields in window.anchor_field_edits.values():
        for name, widget in fields.items():
            set_help(widget, INTERPOLATE_HELP[name])
    # Interpolate A/B fields share column headers.
    for name, label in window.interpolate_header_labels.items():
        set_help(label, INTERPOLATE_HELP[name])
    for fields in window.swap_field_edits.values():
        for name, widget in fields.items():
            set_help(widget, SWAP_HELP[name])
    # Visible Swap fields share frame/identity column headers.
    fields = window.swap_field_edits['begin']
    grid = fields['frame'].parentWidget().layout()
    for name,column in (('frame',2),('ids',3)):
        set_help(grid.itemAtPosition(0, column).widget(), SWAP_HELP[name])
    bind_label_help(window)


DIALOG_HELP = {
    'ScriptDialog': {
        'destination': 'A new folder for the script, selected annotations and optional reference results.',
        'mode': 'All modes analyse the current snapshot. Audit edit commands or changes between saves separately.',
        'interpolation': 'Automatic infers the interpolation rule from edit dates. Select a rule explicitly if the editor version is known.',
        'ranges': 'Inclusive source frames, counted from 1. Separate ranges with commas.',
        'ids': 'Use a comma-separated list of track IDs. Leave blank for all IDs.',
        'classes': 'Use exact class names separated by commas. Leave blank for all classes.',
        'reference': 'Run the script during export and save reference files for later verification.',
        'extrapolated': 'Allow positions outside the measured scale domain where the calibration supports extrapolation.',
        'export_btn': 'Create a separate folder without saving or changing the open annotation file.',
    },
    'ManualTrackMetadataDialog': {
        'trk_capture_frame': 'Calibration frame in the Tracker source timeline.',
        'trk_video_reference': 'Enter a video frame number or a Frame marker reference such as ${capture_frame}.',
        'trk_fps': 'Tracker source frame rate, used for temporal alignment.',
        'trk_align_first_frame': 'First Tracker source frame represented by the imported points.',
        'trk_align_last_frame': 'Last Tracker source frame represented by the imported points.',
        'trk_reverse': 'Reverse the imported frame axis before aligning the two reference frames.',
        'scale_px_per_cm': 'Image pixels per centimeter for conversion from manual physical coordinates.',
    },
    'ExportSettingsDialog': {
        'range_edit': 'Inclusive export interval. Examples: 1-2990, -2990, or 1-. This does not delete annotation rows outside the interval.',
        'range_start_end_check': 'Use bout Start and End as the export bounds. Unchecking restores the custom interval.',
        'ffmpeg_edit': 'FFmpeg executable used to encode the annotated output video.',
        'encoder_combo': 'Output video encoder. Hardware encoders require a compatible FFmpeg build and device.',
        'preset_combo': 'Speed/compression preset for the selected encoder.',
        'quality_spin': 'Encoder-specific quality value. This controls video compression, not detection confidence.',
        'workers_spin': 'Number of CPU overlay render workers for video export.',
    },
    'BatchInferenceDialog': {
        'add_btn': 'Add source videos to the batch queue.',
        'clear_btn': 'Remove selected queue entries without deleting their source files.',
        'out_dir_edit': 'Destination folder for batch inference output.',
        'browse_btn': 'Choose the batch output folder.',
        'start_btn': 'Start queued tasks using settings captured when each task starts.',
        'delay_btn': 'Move selected queued tasks to the end; running and completed tasks are unchanged.',
        'pause_btn': 'Pause or resume active batch processing.',
        'stop_btn': 'Request cancellation of batch processing; complete cache frames remain available.',
        'parallel_spin': 'Maximum number of simultaneous inference tasks; each task consumes memory and possibly GPU memory.',
        'auto_parallel_check': 'Choose batch concurrency automatically from available resources.',
        'same_folder_check': 'Place each result beside its source video instead of the common output folder.',
    },
}


def install_dialog_help(dialog):
    apply_help(dialog, DIALOG_HELP.get(type(dialog).__name__, {}))
    bind_label_help(dialog)


# Static explanations and parameterized messages, grouped by page/control.
TEXT = {'boutlist.undo': 'Undo the last saved cell edit in this Boutlist (Ctrl+Z). Available in Edit mode. Annotation History is separate.',
        'tracking.advanced.candidate_strategy': 'Combined uses the original average Luma/Gradient response to propose positions. Multi-channel lets enabled appearance channels propose additional positions, then removes nearby duplicates and evaluates all candidates with the same five weighted scores. It may recover targets missed by the combined response and may also admit additional distractors.',
        'tracking.advanced.candidate_budget': 'Maximum spatial candidate positions per template and searched pose (1-128). The original budget is 12. A larger budget improves coverage but increases scoring cost; rotation/scale searches multiply this work. Consider 24 when comparing Multi-channel.',
        'tracking.advanced.color_method': 'Mean compares mean BGR colors. HSV histogram compares coarse hue/saturation distributions with a Bhattacharyya-based similarity. Low-saturation pixels ignore hue. The Color weight is reused. Histogram comparison may distinguish similar mean colors, but small or changing targets can give noisy distributions. Changing this option pauses Auto and recalibrates weights when a confirmed current position is available.',
        'tracking.advanced.guard_update': 'When enabled, accepting a position and learning its appearance are separate decisions. Evolution/Tether update only after the same template wins the required consecutive matches and both update thresholds pass. Accepted positions are still recorded. Poor matches, manual corrections and template changes reset the streak. Disabled preserves the original update-after-every-accepted-match behavior.',
        'tracking.advanced.update_score': 'Minimum match Score required for learning template appearance, expressed as a percentage. The normal Track Motion Score threshold still controls whether a position is accepted.',
        'tracking.advanced.update_margin': 'Minimum spatial runner-up score difference required for learning template appearance, expressed in percentage points. The normal Track Motion Margin threshold still controls position acceptance.',
        'tracking.advanced.preview_stride': 'Preview one picture every N automatically tracked frames (1 = every frame). Matching and template updates still process every frame. Pauses, failures and manual actions refresh immediately.',
        'tracking.advanced.update_streak': 'Number of consecutive reliable matches won by the same template before allowing appearance updates. Values below the update thresholds reset the count. This does not delay recording accepted positions.',
        'tracking.update.waiting': 'Waiting',
        'tracking.update.updating': 'Update allowed',
        'tracking.update.collecting': 'Collecting evidence',
        'tracking.update.confidence': 'Update held',
        'tracking.update.corrected': 'Manual correction',
        'tracking.update.poor': 'No accepted match',
        'stash.new': 'Create and select a new draft at the current frame, using the current Edit identities. The common Range does not determine this first point.',
        'stash.connect': 'Connect the current frame to the last point recorded in the selected draft. The intervening frames become part of its range. The draft target stays unchanged; no annotations are edited.',
        'stash.add_point': 'Append only the current frame to the selected draft, without filling the gap from its previous point. This frame becomes the starting point for the next Connect operation.',
        'stash.store_selected': 'Replace the selected draft with the chosen input group, or create a draft when none is selected. Custom names are retained. No annotation edit is executed.',
        'stash.source': 'Focused inputs stores the last focused operation input group, including related fields. Target / Source and endpoint IDs stay in separate parts. Choose an explicit source to override it.',
        'stash.append': 'Append the chosen input group to the selected draft, or create one. IDs and intervals are combined without filling gaps; endpoint tools retain the outermost available endpoints. Custom names are retained. No annotation edit is executed.',
        'stash.locate': 'Click this arrow to select the draft and seek to its first frame. Start and End can also locate either boundary.',
        'filter.find': 'Find text in the displayed table columns and select the matching row. Rows searches Current frame or the open Selected ID table; IDs searches the ID summary tables. Repeated searches advance and wrap within the current view. Enter in the search box also runs Find. Existing filter restrictions remain in effect.',
        'filter.find_none': 'No displayed row contains: {text}',
        'filter.find_hit': 'Found row {index} of {total}. Find again for the next match.',
        'operations.edit.quick_delete': 'Delete the current Edit ID/Range selection, using exactly the same scope, confirmation and undo behavior as Edit > Box > Delete.',
        'operations.interpolate.clear': 'Clear both Interpolate endpoint rows, cached anchor geometry and their timeline labels. Annotation data and the common ID/Range inputs are unchanged.',
        'operations.interpolate.goto': 'Seek to the entered frame if it is valid, and select the existing ID or manual trajectory entered on this row. Missing or invalid entries are skipped independently without a warning.',
        'operations.swap.clear': 'Clear both Swap endpoint rows, cached endpoint identities and their timeline labels. Annotation data and the common ID/Range inputs are unchanged.',
        'operations.swap.goto': 'Seek to the entered frame if it is valid, and select the existing numeric IDs entered on this row. Missing or invalid entries are skipped independently without a warning.',
        'operations.interpolate.delete_interval': 'Delete annotations for the target recorded in A/B, independently of the common Edit ID, Range and All frames controls. Endpoints are kept unless Include endpoints is selected. The whole operation can be undone.',
        'operations.interpolate.delete_target': 'Select an endpoint target, or enter a numeric ID or an existing manual trajectory name. A/B must identify a target; the common Edit ID field is not used.',
        'operations.interpolate.delete_frames': 'Both endpoint frames must lie within the current video.',
        'operations.interpolate.delete_endpoints': 'Also delete the A and B frames. Leave unchecked to keep both anchors and delete only the frames strictly between them.',
        'data.display.trail_frame_ranges': 'Show trail geometry only within these decoded-picture ranges, including their endpoints. Leave blank for no range restriction. Use comma-separated frames/ranges, for example 100-300, 500-800. Applies to automatic/manual trails, pinned IDs, preview, export and trail picking. It does not delete data. Save settings to retain it.',
        'timeline.snap_hover': 'Seek to frame {v0}',
        'boutlist.fill_copy': 'Copy fill',
        'boutlist.fill_series': 'Fill series',
        'boutlist.fill_handle': 'In Edit mode, move to the lower-right corner of the current cell and drag along its row or column. On release, choose Copy fill or Fill series. Copy fill repeats the original text. Fill series increments numeric values by 1 down or right, decrements them by 1 up or left, and preserves leading zeros and decimal places; other text is copied. The entire fill is saved together and can be undone in one step. Select adjacent cells in one row to fill several columns together up or down, independently per column.',
        'timeline.ffprobe_missing': 'FFprobe is unavailable. Check Display > Decoder > FFprobe.',
        'timeline.output_waiting': 'Output queued until picture identities are verified. Preview and editing remain available.',
        'timeline.index_error': 'Frame mapping pending: {v0}. Edits are retained; click Retry indexing.',
        'timeline.recovery_advice': '{v0}\n\nEdits are retained. Save a recovery snapshot with Display > Others > Manual snapshot > Save as... before closing. Correct the index error, then click Save or Save as to retry.',
        'file.save_failed': 'Save failed: {v0}',
        'boutlist.redo': 'Redo a Boutlist cell edit (Ctrl+Y). Available in Edit mode. Changes are written to the Boutlist immediately.',
        'boutlist.edit': 'Enable double-click cell editing. Leaving a cell saves changed text immediately. Closing this window does not revert saved cells. Undo and redo are kept for this file until the application exits.',
        'boutlist.browse': 'While Edit is enabled, double-click a cell, then click Browse. Existing relative paths are resolved from the application folder first, then the Boutlist folder. An existing file is preselected; a directory is opened. Empty or missing paths start in the Boutlist folder. The selected file is saved immediately as an application-relative path on the same drive, or an absolute path across drives. Use Boutlist Undo to revert it. Canceling file selection leaves any text already committed unchanged.',
        'boutlist.browse_cell': 'Double-click the cell you want to edit, then click Browse to choose a file for that cell.',
        'boutlist.browse_title': 'Select file for {v0}',
        'boutlist.open': 'Open the selected bout and bring the main window forward while keeping this window open. Selecting the currently open bout keeps its files and unsaved edits loaded.',
        'transport.frame_count': 'Total navigable frames: {v0}. Frame numbers follow decoded-picture order, starting at 1.',
        'timeline.frame_count_mismatch': 'The annotation file contains frame {v0}, but this video has {v1} decoded pictures. Navigation is limited to the video; annotation rows are retained.',
        'inference_controller.scroll': 'Unwrapped status text. Scroll horizontally for complete paths; select text '
                                'to copy. Rate is processing speed relative to real time.',
 'inference_controller.combo': 'Raw only stores YOLO/tracker output in one SQLite project. Raw + Postprocess stores raw and final rows together; '
                                 'Replay reads embedded raw without running YOLO and creates a self-contained result.',
 'inference_controller.cache_btn': '{v0}\n'
                                   '{v1}; committed through frame {v2}\n'
                                   'Click Choose raw again to exit the preview; no files are deleted.',
 'inference_controller.cache_btn_2': 'Choose an upstream SQLite cache for this video. Explicit Raw edits modify the cache; Replay does not run YOLO.',
 'inference_controller.main_inference_model_info_label': 'Read from the selected checkpoint, not the renamed '
                                                      'file.',
 'inference_dialogs.action': 'Run all committed raw frames with final cleanup and create one self-contained SQLite project.',
 'inference_dialogs.action_2': 'Cancel pending computation; keep the previous picture.',
 'inference_dialogs.action_3': 'Go to the previous event of the focused track.',
 'inference_dialogs.action_4': 'Go to the next event of the focused track.',
 'inference_dialogs.action_5': 'Restore normal preview emphasis.',
 'inference_dialogs.clear_btn': 'Remove selected tasks only. Running tasks stop first; output files are '
                                'never deleted. Delete has the same effect.',
 'inference_dialogs.delay_btn': 'Move selected queued tasks to the end. Running and completed tasks are '
                                'unchanged.',
 'inference_dialogs.start_btn': 'Start/resume selected tasks, or all tasks if nothing is selected. Selected '
                                'queued tasks move to the front. New launches use the current Inference '
                                'settings.',
 'inference_dialogs.pause_btn': 'Pause selected tasks, or all if nothing is selected. Paused workers keep '
                                'their process/GPU slot; Start resumes them.',
 'inference_dialogs.stop_btn': 'Stop selected tasks, or all if nothing is selected. Restarting a stopped '
                               'task creates a new run from frame 1.',
 'inference_dialogs.preview_label': 'Visible interval around the fixed anchor. Extra tracking context is '
                                    'computed automatically; full replay is needed for final results.',
 'inference_dialogs.before_spin': 'Visible seconds before the anchor frame.',
 'inference_dialogs.after_spin': 'Visible seconds after the anchor frame.',
 'inference_dialogs.anchor_btn': 'Apply Before / After around the current player frame and calculate the preview.',
 'inference_dialogs.stop_preview_btn': 'Stop preview calculation; keep completed results.',
 'inference_dialogs.loop_check': 'Loop the selected preview range in the existing player.',
 'inference_dialogs.view_combo': 'Current draft, a kept trial, raw detections, or reviewed annotations '
                                 '(Off).',
 'inference_dialogs.keep_btn': 'Keep the completed current result and its settings; up to five trials per '
                               'video.',
 'inference_dialogs.update_btn': 'Replay the current draft now. Does not run YOLO or load annotations.',
 'inference_dialogs.scheme_combo': 'Choose a preset or kept trial for the editable Reference column. '
                                   'Selection does not change Current; reference edits never overwrite its '
                                   'source.',
 'inference_dialogs.use_btn': 'Copy the scheme into the editable Current column; the kept trial is '
                              'unchanged.',
 'inference_dialogs.table_horizontalHeaderItem_2': 'Editable reference copy. Yellow means different from '
                                                   'Current. Use reference to preview it as Current.',
 'inference_dialogs.table_horizontalHeaderItem_3': 'Read-only parameters of the displayed result. Red means '
                                                   'different from Current, including stale results while '
                                                   'updating.',
 'inference_dialogs.load_btn': 'Apply settings, then explicitly import the full result into reviewed '
                               'annotations.',
 'inference_dialogs.cancel': 'Discard draft settings and restore the previous display. Explicitly exported '
                             'files are not deleted.',
 'inference_dialogs.apply': 'Save Current settings for future runs, keep the preview and close.',
 'inference_dialogs.button': 'Read or export a complete parameter snapshot. Does not run code or overwrite '
                             'annotations.',
 'inference_dialogs.reference': 'Temporary reference value only. Use reference copies it into Current for '
                                'preview; the source preset/trial is unchanged.',
 'tracking_controller.rate_label': 'Decode wait {v0:.1f} ms · match {v1:.1f} ms · display preparation {v2:.1f} ms.',
 'data.display.settings_scope': 'Choose All or one Display group. Save settings writes only this scope. Other unsaved groups remain pending.',
 'data.boutlist_fields.edit': 'Bout-list CSV column for {v0}. Enter the exact header, including case. Blank '
                              'disables reading and writing this item. Save settings (All or Boutlist fields) activates and saves the mapping; '
                              'annotation database field names stay unchanged.',
 'data.display.pick_trail_check': 'Hover a trail position within the picking range to identify its ID/frame; '
                                  'click the hovered point to seek only when it belongs to a visible connected trail. Points outside the hover range cannot be clicked. Nearby candidates prefer the frame closest in time to the current frame. Hidden points provide hover feedback only. Hold Ctrl to suspend trail hover and picking temporarily; '
                                  'picking stays suspended for 3 seconds after release, then resumes according to the original setting. Alt+click remains Tracking manual takeover.',
 'data.display.pick_progress_check': 'Hover the progress bar to mark the nearest trajectory point within the '
                                     'picking range without seeking. Trail visibility, length and trail frame-range limits do not restrict this feedback. Prefer the active ID when frame '
                                     'distances tie.',
 'data.display.camera_canvas_expand_check': 'Fix the background, Axis and grid in the viewer. The video moves on a '
                                            'canvas that accommodates camera-motion offsets.',
 'data.display.overlay_preview_backend_combo': 'OpenGL uses the active OpenGL driver (NVIDIA, AMD, or Intel) '
                                               'for retained geometry and glyph sprites. Qt raster uses the '
                                               'legacy QPainter/OpenCV composition path and can optionally '
                                               'accelerate selected heavy layers with CUDA. Auto prefers '
                                               'OpenGL and asks before falling back.',
 'data.display.overlay_packet_workers_spin': 'Background frame-packet preparation workers. 0 uses one '
                                             'worker, which avoids GIL and shared-cache contention on the '
                                             'retained path. Use a larger explicit value only after '
                                             'profiling the current data.',
 'data.display.overlay_packet_prefetch_frames_spin': 'Future compact frame packets prepared at low priority. '
                                                     'Seek/goto cancels stale generations before they can '
                                                     'reach the canvas.',
 'data.display.overlay_packet_cache_mib_spin': 'LRU memory budget for reusable compact frame packets, in '
                                               'MiB.',
 'data.display.overlay_render_mode_combo': 'Qt/OpenCV CPU raster fallback; retained OpenGL is selected '
                                           'above.',
 'data.display.gpu_tf32_check': 'Allow TensorFloat-32 for supported CUDA math. This trades some numerical '
                                'precision for speed where the device and operation support it.',
 'data.display.gpu_trail_raster_check': 'Rasterize trail lines on CUDA when GPU overlay is enabled. If '
                                        'unavailable, an explicit fallback prompt is shown.',
 'data.display.gpu_geometry_check': 'Rasterize boxes, points, and manual/selected/matched markers on CUDA. '
                                    'Transfers can outweigh the benefit for small layers; compare frame '
                                    'timings with the option on and off.',
 'data.display.gpu_canvas_warp_check': 'Warp expanded camera-motion frames on CUDA. Compare frame timings '
                                       'with the option on and off; transfers can outweigh GPU savings.',
 'data.display.trail_alpha_bucket_spin': 'Trail alpha quantization step. Larger steps reduce the number '
                                         'of opacity levels; 1 preserves exact opacity values.',
 'data.display.trail_color_bucket_spin': 'Trail color quantization step. Larger steps reduce the number '
                                         'of color levels; 1 preserves exact per-sample colors.',
 'data.display.gpu_layer_cache_limit_spin': 'Maximum number of pre-rasterized overlay tensors kept on CUDA. '
                                            'It mainly benefits simple/static trails; 0 disables this cache.',
 'data.display.overlay_preview_workers_spin': 'CPU workers for preview cache rasterization and CPU fallback; '
                                              '1 is the conservative default.',
 'data.display.overlay_export_workers_spin': 'CPU export workers; keep 1 unless profiling shows a benefit.',
 'data.display.overlay_preview_batch_spin': 'Maximum future trail frames organized in one preview timer '
                                            'pass. This currently runs on the GUI thread; use 1 for '
                                            'responsive seek and controls.',
 'data.display.overlay_export_batch_spin': 'Frames sent through the export compositor per batch. Larger '
                                           'batches can improve throughput but require more memory and '
                                           'increase cancellation latency.',
 'data.display.overlay_export_decode_queue_spin': 'Decoded frame batches queued ahead of export. Larger '
                                                  'queues can hide decoding delays but use more RAM; '
                                                  'compare export timings before increasing this value.',
 'data.display.overlay_prefetch_frames_spin': 'Future trail frames scheduled during playback. Dynamic-trail '
                                              'organization is GUI-thread work, so 0 is recommended for long '
                                              'bouts.',
 'data.display.overlay_cache_layers_check': 'Cache rasterized simple/static trail layers so they are not '
                                            'redrawn every frame. Dynamic gradient trails have little '
                                            'long-term reuse.',
 'data.display.trail_shader_check': 'Compute trail color, width and opacity from picture age on the GPU. '
                                    'Shared by playback, pending Tracking trails and OpenGL video export. Qt '
                                    'raster and unsupported shader configurations use the existing renderer; '
                                    'the status below explains the fallback. No CUDA dependency is required.',
 'data.display.playback_no_drop_check': 'Present every frame in order. Playback may run slower than the '
                                        'selected speed when decoding or Overlay preparation cannot keep up.',
 'data.display.playback_correct_speed_check': 'Keep elapsed playback time close to the selected speed. '
                                              'Frames may be skipped when decoding or rendering cannot keep '
                                              'up.',
 'data.display.recovery_snapshot_btn': 'Write a recovery snapshot now. It is restored only after an unclean '
                                       'shutdown.',
 'data.display.recovery_save_as_btn': 'Save a named recovery snapshot that can be opened manually.',
 'data.display.recovery_open_btn': 'Open a manually saved recovery snapshot.',
 'data.display.field': 'Maximum pickable frames ',
 'data.display.field_2': ' the current video frame; 0 allows only the current frame on this side. Disabled '
                         'trail directions remain unpickable; trail display length does not limit picking.',
 'data.manual.manual_binding_refresh_btn': 'Refresh the Binding table from the current Match and annotation '
                                           'state.',
 'data.manual.manual_binding_compact_check': 'Merge adjacent Binding rows when their automatic ID and '
                                             'review/final state are identical. This changes display only.',
 'operations.camera.camera_track_anchor_btn': 'Track the selected background anchor in Tracking > Track '
                                              'Motion. Preview first; Finish creates one Camera undo entry.',
 'operations.inference.inference_batch_size_spin': 'YOLO frames per GPU batch. Larger values can improve GPU '
                                                'utilization but use more VRAM.',
 'operations.inference.inference_batch_wait_spin': 'Maximum seconds to wait before running a partially filled '
                                                'YOLO batch. 0 waits until the batch is full or the video '
                                                'ends.',
 'operations.inference.inference_predict_workers_spin': 'Parallel YOLO predict workers for '
                                                     'predict_integrator/process_integrator. '
                                                     'process_integrator loads one model per worker process.',
 'operations.inference.inference_model_info_label': 'Read from the selected trusted checkpoint; unknown fields '
                                                 'are not guessed from its filename.',
 'operations.inference.inference_yolo_conf': 'Confidence floor: retain YOLO/tracker candidates at or above this '
                                          'value. With Dual confidence off this is the single threshold. '
                                          'Lowering it requires new inference if the cache discarded these '
                                          'candidates.',
 'operations.inference.inference_main_conf': 'Main confidence: normal association and new identities require '
                                          'this value. Lower-confidence retained observations can only '
                                          'support existing confirmed identities. Enable Dual confidence in '
                                          'Postprocess settings; this threshold is replayable.',
 'operations.inference.inference_yolo_iou': 'IoU for ordinary bbox NMS. Inactive with native NMS-free '
                                         'inference; unrelated to postprocess association IoU.',
 'operations.inference.inference_yolo_imgsz': 'Inference size, rounded to the nearest multiple of 32 (ties '
                                           'round up). rect=True is fixed. A model with a larger stride may '
                                           'pad further.',
 'operations.inference.inference_yolo_max_det': 'Maximum upstream detections per frame; requires new inference.',
 'operations.inference.inference_yolo_nms': 'Auto preserves the model default. False requires a native NMS-free '
                                         'head; older Ultralytics versions use end2end internally. This is '
                                         'not export-time NMS.',
 'operations.inference.inference_yolo_augment': 'Test-time augmentation. Slower; support depends on the '
                                             'model/head. Requires new inference.',
 'operations.inference.inference_yolo_agnostic_nms': 'Class-agnostic suppression with ordinary NMS. In '
                                                  'supported end-to-end heads this instead controls '
                                                  'class-agnostic output selection; it does not enable IoU '
                                                  'NMS.',
 'operations.inference.inference_settings_btn': 'Postprocess settings: edit parameters, then click Center here / Update '
                                             'to preview, keep trials, or run full exact replay.',
 'operations.inference.controller_load_btn': 'Load the generated result database for editing and saving. Existing '
                                             'annotations require confirmation.',
 'operations.inference.inference_model_edit': 'Upstream model: changing this requires a new raw inference run.',
 'operations.inference.inference_pipeline_combo': 'Upstream inference pipeline: changing this requires a new '
                                               'raw run.',
 'operations.inference.inference_show_frame_check': 'Follow inference progress with synchronized video and '
                                                 'overlays. Disabling does not stop inference.',
 'operations.inference.inference_output_edit': 'Output directory for SQLite projects containing raw, final rows and provenance. Each run '
                                            'uses a separate destination.',
 'operations.inference.inference_device_combo': 'Upstream inference device. Changes affect the next inference '
                                             'run; replay needs no GPU.',
 'operations.inference.inference_half_check': 'Use half precision when supported. Changing this requires a new '
                                           'inference run.',
 'operations.inference.inference_batch_size_spin_2': 'Maximum upstream inference batch size. Larger batches may '
                                                  'require substantially more VRAM. This is a frame count, not a memory size. '
                                                  'Actual batch size also depends on Batch wait and decoded frames; later batches '
                                                  'can be larger than the first warm-up batch. Start small when changing model or image size.',
 'operations.inference.inference_batch_wait_spin_2': 'Maximum batch formation wait in seconds. Applies to the '
                                                  'next inference run, not postprocessing.',
 'operations.inference.inference_predict_workers_spin_2': 'Workers are not used by track_batch; Ultralytics '
                                                       'track runs as one batched stream.',
 'operations.inference.inference_predict_workers_spin_3': 'Thread workers inside one inference process. Each '
                                                       'worker has a YOLO model instance.',
 'operations.inference.inference_predict_workers_spin_4': 'Process workers. Each worker is a child process with '
                                                       'its own YOLO model instance.',
 'operations.edit.clear_id_btn': 'Clear ID selection',
 'operations.edit.id_jump_btn': 'Select IDs from the ID field',
 'operations.edit.change_confirm_check': 'Checked: confirm Change position, Change class and Delete; partial: confirm '
                                         'Change class and Delete; unchecked: skip confirmation for these commands.',
 'operations.edit.add_class_combo': 'Class used when adding a missing box through Box Apply or changing an '
                                    'existing class.',
 'operations.edit.choose_range_btn': 'Draw a rectangle on the video and select annotations according to the '
                                     'chosen spatial rule.',
 'operations.edit.apply_change_btn': 'Enter the selected position-edit mode; while active this button '
                                     'applies the edit.',
 'operations.edit.add_apply_btn': 'Add a box using the shared ID field when present; blank ID creates the '
                                  'next unused ID.',
 'operations.edit.split_btn': 'Change ID within Range. A single frame splits from that frame forward, or backward when Reverse is on.',
 'operations.edit.find_duplicate_id_btn': 'List IDs that occur more than once in the same frame.',
 'operations.file.file_annotation_select_btn': 'Select opens an annotation file and offers Append or Replace. '
                                   'Replace loads that file and its saved history. Close removes the selected '
                                   'source from this review. Selecting a raw cache opens it for preview.',
 'operations.match.widget': 'Alignment is shared by all manual tracks. Reopen every finalized track before '
                            'changing it.',
 'operations.metadata.target_only': 'Apply Start–End inclusively to reviewed annotations for both Save and Save as. '
                                    'Save updates the current result; Save as exports a separate segment. Keep original '
                                    'frame numbers and all in-memory annotations. Embedded raw detections and audit '
                                    'history retain their source coverage. Clear this option to save all working annotations.',
 'operations.profiler.profiler_enable_check': 'When enabled, records show_frame phase timings. When '
                                              'disabled, it does not collect samples.',
 'operations.scale.reference_frame': 'Ruler reference frame: {v0}',
 'operations.scale.line_frame': '{v0} placed at Frame={v1}',
 'operations.scale.diagnostic': 'Selected model: {v0}',
 'operations.scale.diagnostic_2': 'Lines: {v0}',
 'operations.scale.diagnostic_3': 'Metric lengths: {v0}',
 'operations.scale.diagnostic_4': 'Angle constraints: {v0}',
 'operations.scale.diagnostic_5': 'Affine metric rank: {v0}/3',
 'operations.scale.diagnostic_6': 'Homography metric rank: {v0}/5',
 'operations.scale.diagnostic_7': 'Condition: {v0}',
 'operations.scale.diagnostic_8': 'CV length error: {v0:.3g}%',
 'operations.scale.diagnostic_9': 'CV length error: N/A',
 'operations.scale.diagnostic_10': 'Fit/CV diagnostics aid review. Analysis evaluates the accepted numerical model saved in SQLite; it does not refit the original observations.',
 'operations.scale.diagnostic_11': 'Condition number: {v0:.4g}',
 'operations.scale.diagnostic_12': 'Fit RMS: {v0:.4g} cm',
 'operations.scale.diagnostic_13': 'Max length residual: {v0:.4g} cm',
 'operations.scale.diagnostic_14': 'Angle RMS: {v0:.4g}°',
 'operations.scale.diagnostic_15': 'Max CV length error: {v0:.3g}%',
 'operations.tracking.assist': 'Shared by manual and automatic marks. A refinement must contain the '
                               'specified point, remain nearby and have width/height no more than twice the '
                               'seed size (minimum allowance 8 px). Otherwise the original box is retained.',
 'operations.tracking.auto_next': 'Advance one frame after a manual mark. Alt+click enters manual takeover '
                                  'without adding a template. Releasing Alt keeps the session and Track ID. '
                                  'Navigation and playback pause tracking without discarding templates or pending points.',
 'operations.tracking.overwrite': 'Allow Auto to replace occupied frames without prompting. Otherwise Auto '
                                  'pauses before an existing point; Resume asks for permission for this '
                                  'run.',
 'operations.tracking.cancel': 'Discard this uncommitted session. Canvas Escape does the same.',
 'operations.tracking.finish': 'Commit pending edits as one History entry. Canvas right-click does '
                               'the same.',
 'operations.tracking.auto_start': 'Without a template, start/pause manual adding. With a template, '
                                   'run/pause Auto. Enter on the Tracking page operates Start/Pause/Resume. Space controls automatic tracking while it is running or paused; during manual marking and before a session, Space plays/pauses the video. In mouse-guided mode, keep the pointer over the video. '
                                   'Alt+click takes over manually; Resume continues from the correction. '
                                   'If paused with a candidate below the score/margin threshold, Resume confirms that candidate and continues. '
                                   'After entering manual adding, hold Ctrl+Alt to mark the pointer position continuously at the Speed limit; release either key to pause. Reverse controls the direction.',
 'operations.tracking.keyframe': 'Click this button, then choose the feature; or use Alt+Shift+left click '
                                 'directly on the video. Modifier keys alone do nothing. Click Run Auto to '
                                 'start. Different frames add templates; recapturing the same frame replaces '
                                 'that template. Manual marks do not add templates.',
 'operations.tracking.mark_offset': 'On a recognized/keyframe image, click the final target point relative '
                                    'to the feature. Rotate/scale transform this offset with the template. '
                                    'Numeric offsets are in Weights.',
 'operations.tracking.rate_label': "Measured display rate. '(limit Nx)' appears only while inference is "
                                   "waiting for the bottom speed control's frame deadline.",
 'operations.tracking.reverse': 'Track toward frame 1. Changing direction pauses Auto and keeps pending '
                                'points. Manual Auto next also follows this direction during a tracking '
                                'session.',
 'operations.tracking.guided': 'Hold left mouse button to guide the search; release pauses. After a low-score or missing-match stop, an ordinary left click specifies a manual correction. Alt+click takes over at any time. Space can start keyboard-guided tracking while the pointer is over the video.',
 'operations.tracking.score_value': 'Best match score, shown as a percentage. Both Score and Margin must '
                                    'reach their thresholds.',
 'operations.tracking.margin_value': "Best score minus the best competing location's score. Green means at "
                                     'or above the margin threshold.',
 'operations.tracking.evolution': 'Percentage of the accepted match blended into the winning template. 0% '
                                  'keeps its appearance fixed; 100% replaces it with the match before '
                                  'tethering.',
 'operations.tracking.tether': 'Percentage of the original keyframe blended back after Evolution. 100% '
                               'restores the original template each time.',
 'operations.tracking.delete_range': 'Delete pending or existing positions of this target in a frame range. '
                                     'Opening the non-modal range window does not start tracking and leaves the timeline usable. Applying stages the deletion; Ctrl+Z restores '
                                     'the range before Finish.',
 'operations.tracking.template_list': 'Check templates to enable matching; unchecked templates cost no '
                                      'matching time. Select one or more to remove. Selecting previews the '
                                      'image; double-click jumps to its source frame.',
 'operations.tracking.prefetch': 'Decode one following picture while matching the current picture. Queues '
                                 'remain bounded; corrections discard obsolete results.',
 'operations.tracking.match_workers': 'Independent templates can use 1-16 CPU workers. 1 uses serial '
                                      'matching. Frame order and template evolution remain sequential. More '
                                      'workers may not help very small templates; hover Rate to compare '
                                      'compute time.',
 'operations.tracking.template_preview': 'Frame {v0}: {v1} x {v2} px. Ctrl+wheel zooms at the pointer; '
                                         'middle-drag pans; double-click resets the view.',
 'operations.tracking.edit_curve': 'Preview starts editing; the pressed Discard button cancels it. Parameters update only an active preview. Orange arrows show frame direction; hover to inspect or double-click to seek (except Draw). Apply commits one History step; Ctrl+Z first undoes preview edits.',
 'operations.tracking.edit': "Target offset in this template's original pixels. The recognized rotation and "
                             'scale transform the vector.',
 'operations.tracking.label': '{v0} >= {v1:g}%. Both Score and Margin must pass. Values describe the last '
                              'attempted match.',
 'operations.tracking._tracking_delete_edit': 'Frame ranges, e.g. 100-140, 200. Both endpoints are included. '
                                              'The video timeline remains usable while this window is open.',
 'operations.trajectory.pick_trail': 'Hover ID trails to show a 10 px ID-colored ring, class / ID / '
                                     'frame label and timeline marker. Clicks use the hovered point only when it belongs to a visible connected trail and is within the hover range. Nearby candidates prefer the closest frame in time. Hidden points provide feedback only. Hold Ctrl to suspend trail hover and picking temporarily; '
                                     'picking resumes 3 seconds after release according to the original setting. Alt+click remains '
                                     'Tracking manual takeover.',
 'operations.trajectory.pick_segment': 'Pressed Set: endpoint buttons store the current frame. Released Set: '
                                       'endpoint buttons seek to the stored frame. All frames in the Edit header selects the whole ID; '
                                       'the frame-window button limits editing around the current frame.',
 'operations.trajectory.add_anchor': 'Add a control anchor at the current frame without changing the path. '
                                     'You can also drag any point or the middle of a segment.',
 'operations.trajectory.mapping': 'Keep timing uses original frame-time fractions. Project ordered fits '
                                  'points to the edited curve without reversing frame order; this can change '
                                  'estimated speed.',
 'operations.trajectory.fill_gaps': 'Create missing frames inside the chosen interval in this preview. These '
                                    'are curve estimates, not successful automatic detections.',
 'operations.trajectory.corners': 'Protect sharp turns. Disable to remove isolated spikes that may otherwise '
                                  'be treated as corners.',
 'operations.trajectory.algorithm': 'Median removes spikes; Savitzky-Golay fits short windows; Smoothing '
                                    'spline reduces curvature; Simplify controls uses a geometric tolerance '
                                    'while retaining every frame.',
 'operations.trajectory.strength': 'Smoothing spline regularization. Larger values make the result smoother; '
                                   '0 keeps the original points.',
 'operations.trajectory.tolerance': 'Source-pixel tolerance for control-point simplification and corner '
                                    'detection.',
 'operations.trajectory.max_deviation': 'Maximum displacement per point in the chosen fitting coordinates; 0 '
                                        'preserves positions.',
 'operations.trajectory.stabilized': 'Fit in the existing Camera compensation coordinates and transform each '
                                     "result back to that frame's source coordinates.",
 'operations.trajectory.pick_center': 'Click the video to set the transformation pivot in source-image '
                                      'pixels. Positive rotation is counterclockwise; offsets are applied '
                                      'after scaling and rotation.',
 'operations.trajectory.hint': 'Choose a frame range and press Preview. Draw with the left mouse button. '
                               'Each completed stroke has a local Undo; mouse speed is ignored. Middle drag '
                               'and Ctrl+wheel retain their normal navigation gestures.',
 'operations.trajectory.influence': '0% retains every original position exactly; 100% follows the chosen '
                                    'preset. Blend arc progress, preserving picture numbers, path order and '
                                    'locked anchors. Missing annotation intervals are processed separately.',
 'operations.trajectory.acceleration': 'Constant tangential acceleration: -100% decelerates to rest; 0% is '
                                       'uniform speed; +100% accelerates from rest. This does not impose '
                                       'constant XY acceleration through a turn.',
 'operations.trajectory.turns': 'Higher values put more frames near sharper bends. This is a motion '
                                'assumption, not a measurement of the original flight speed.',
 'operations.trajectory.transition': 'Ease: length of the smooth starting/stopping ramps. Curvature-aware: '
                                     'stronger limits on acceleration between straight parts and bends.',
 'operations.trajectory.endpoints': 'Keep retains estimated endpoint speed for Ease. Stop requests zero '
                                    'speed at both ends for Ease or Curvature-aware. Endpoint positions are '
                                    'always retained.',
 'operations.trajectory.whole_curve': 'Toggle a window extending the displayed frame count before and after the current frame, independently of ID or A/B inputs. Double-click to edit a positive radius. Navigation and radius changes immediately update its timeline band. Preview still requires an ID; pending edits and undo history are retained across windows.',
 'operations.trajectory.button': 'Set mode: store the current frame. Go mode: seek to this endpoint. Either '
                                 'endpoint can be earlier. All frames overrides the interval.'}



def help_message(key, **values):
    """Translate the template before substituting values."""
    text = tr(TEXT[key])
    return text.format(**values) if values else text


TEXT.update({
    'inference.preview.raw_mixed': 'Compare Raw with loaded postprocess results. Completed ranges remain loaded.',
    'inference.preview.changes': 'Ignore ID renumbering. Unchanged overlays fade to 30%; discarded Raw boxes are black.',
    'inference.preview.save': 'Save the displayed Raw/Mixed/Trial source as a normal annotation database; review data stays unchanged.',
    'inference.preview.apply_raw': 'Copy manual box/class edits, additions and deletions to Raw. Stable ID renumbering is not copied.',
    'inference.preview.reprocess': 'Recompute loaded ranges containing directly edited Raw frames, using each range\'s config and preceding context.',
    'types.marker_types': 'Choose the marker fields and their styles. Save settings applies the changes.',
    'display.hud.frame': 'Show the current decoded frame number and total frame count in the fixed HUD. Video export uses the same setting.',
    'display.hud.time': 'Show the elapsed time and total duration of the source video in the HUD. Video export uses the same setting.',
    'display.hud.scale': 'Show a scale bar using the current calibration. Preview accounts for display zoom; export uses output pixels.',
    'display.hud.counts': 'Show configured object counts for the current frame. Video export uses the same setting.',
    'display.hud.events': 'Show Start, End and Capture on their frames, together with active Events. Video export uses the same setting.',
    'display.hud.camera': 'Show the camera keyframe label and camera-motion displacement when enabled in Camera settings. Size controls the keyframe label; Cam uses 40% of that size.',
    'display.hud.position': 'Position is horizontal L/C/R (Left/Center/Right), vertical T/M/B (Top/Middle/Bottom), then an integer priority, for example L, B, 2. At the same position, smaller priorities are placed closer to the top/bottom edge, or closer to the middle for M. Equal priorities follow the order of these HUD rows. Invalid input restores the last valid position when editing finishes.',
    'display.hud.font_size': 'Font size in points for this HUD type only. Preview and exported video use the same setting. Annotation ID fonts have separate settings.',
    'display.hud.color': 'Font color for this HUD type in preview and exported video; the Scale row also colors its scale bar.',
    'display.hud.outline_color': 'Outline color for this HUD type in preview and exported video.',
    'display.hud.outline_width': 'Outline thickness in pixels. Zero disables the outline.',
    'export.crop_x': 'X coordinate of the left edge of the exported picture region, measured in output-canvas pixels before cropping. Zero is the left edge of the full canvas.',
    'export.picture_range': 'Output-canvas region included in the exported video. The default covers the full picture, including the expanded area in Fixed canvas mode. Coordinates are measured before cropping. This selection belongs to the current video and is not saved in settings.ini.',
    'export.crop_y': 'Y coordinate of the top edge of the exported picture region, measured in output-canvas pixels before cropping. Zero is the top edge of the full canvas.',
    'export.crop_w': 'Width of the exported picture region in pixels. Odd output sizes receive one padding pixel for YUV 4:2:0 encoding.',
    'export.crop_h': 'Height of the exported picture region in pixels. Odd output sizes receive one padding pixel for YUV 4:2:0 encoding.',
    'export.crop_pick': 'Select the output picture region in the main video canvas. Drag to draw, drag handles to resize, or drag inside a smaller region to move. Click this button again to finish. The shaded area is excluded. Closing Export settings retains the current video\'s range and picture selection; the File page continues to preview them.',
    'export.renderer_follows': 'Video export follows Overlay renderer > Preview backend. Qt raster uses QPainter without creating an OpenGL context; OpenGL uses the retained OpenGL renderer.',
    'model.none': 'No model file is selected.',
    'monitor.open': 'Show a non-activating performance monitor with separate System and Reviewer columns. Reviewer includes this GUI and its child workers. Select CPU/GPU devices or display all. Closing the monitor pauses sampling.',
    'monitor.cpu_devices': 'Show the total, all processor packages, one package, or packages allowed by Reviewer process affinity. CPU threads may migrate; In use means eligible processors, not a fixed processor. This selector changes the System CPU column. Reviewer CPU remains normalized to total machine capacity.',
    'monitor.gpu_devices': 'Show all GPU adapters, one adapter, or adapters used by Reviewer processes. When idle, In use falls back to the selected inference device. Adapter identities come from DXGI/WDDM on Windows; these numbers need not match CUDA device ordinals.',
    'monitor.reviewer': 'This GUI process plus its current child workers, including inference and decoding. Other reviewer instances and unrelated applications are excluded. RAM is summed process resident memory and may count shared pages more than once. CPU is normalized to total logical CPU capacity.',
    'monitor.cpu': 'System CPU utilization, sampled about once per second. Reviewer CPU covers the GUI and child workers and uses total machine capacity as 100%. Per-package selection only changes the System column.',
    'monitor.memory': 'Physical memory in use / total physical memory. Values include all running applications.',
    'monitor.commit': 'Windows committed memory / system commit limit, read through GetPerformanceInfo. This is separate from physical RAM and dedicated GPU memory. Unavailable on unsupported platforms.',
    'monitor.gpu': 'GPU utilization is separate from VRAM. NVIDIA system values use nvidia-smi when the adapter can be identified uniquely. Windows process values use WDDM counters and the busiest engine after aggregating Reviewer PIDs. Unsupported metrics show N/A. RDP adapter aliases are filtered using native device identities.',
    'monitor.vram': 'Dedicated GPU memory used / physical capacity for the system, and dedicated memory attributed to Reviewer processes. Shared system memory is not additional physical VRAM. Process sums can include shared allocations and need not add up to the system total.',
    'monitor.gpu_commit': 'Windows WDDM Total Committed GPU memory. This is virtual GPU allocation, which can be backed by dedicated or shared memory; it is not physical VRAM usage or a separate fixed VRAM commit limit. Reviewer shows the sum for its PIDs. Unavailable where the OS or driver does not expose this counter.',
    'file.missing_before_close': 'The saved result file is missing on disk:\n{path}\n\nCurrent annotations are still in memory. Save them before exiting?',
    'ids.coordinate_range': 'Minimum and maximum source-image annotation center {axis} for this ID in the displayed records, in pixels. The two values are separated by a comma.',
    'model.missing': 'The selected model file does not exist: {path}',
    'model.no_metadata': 'The model metadata worker returned no metadata. Check the worker runtime and model format.',
    'model.timeout': 'Reading model metadata timed out. The metadata worker was stopped; select the model again to retry.',
    'file.raw_unavailable': 'The associated raw detections cannot be used. Locate the matching raw cache or a result containing it, save reviewed annotations without raw, or cancel. Annotation rows and edit history are kept when raw is omitted.\n\n{error}',
    'inference.embedded_raw': 'This result already contains upstream raw detections:\n{path}\n\nUse its embedded raw detections? Choose No to select an external file. Current annotations are kept.',
    'filter.data_field': 'Actual data column: {column}. Conditions are evaluated on each record before ID aggregation.',
    'weights.mode': 'Fixed uses the entered proportions. Calibrated estimates one shared set when a template is added or Recalculate is pressed, then holds it fixed. Adaptive begins with the same calibration and slowly updates from reliable matches. Candidate generation and feature score formulas remain unchanged.',
    'weights.recalculate': 'Re-estimate shared weights at the current confirmed target position using existing feature scores. Set a template or correct this frame first if its position is unknown. This pauses Auto and preserves pending annotations.',
    'weights.background': 'For Calibrated or Adaptive weights, draw a background/decoy region without the target, at least as large as the template, while the current target position is verified. Calibration reads this region from the calibration frame; the stored region coordinates are reused by later recalibration or new templates, not sampled every tracking frame. This sets appearance weights, not the search area or template. Fixed mode keeps its manual weights. Right-click to restore automatic surrounding-background evidence.',
    'weights.fixed': 'Fixed input weights',
    'weights.waiting': 'Awaiting template calibration',
    'weights.calibrated': 'Shared weights calibrated',
    'weights.insufficient': 'Limited evidence; previous weights retained',
    'weights.manual': 'Adaptive frozen after correction',
    'weights.poor': 'Adaptive frozen: poor match',
    'weights.borderline': 'Adaptive frozen: uncertain match',
    'weights.observing': 'Adaptive: collecting reliable evidence',
    'weights.adapted': 'Adaptive weights updated',
    'weights.effective': 'Effective Luma, Gradient, Color, Edge, Motion weights: {values}. Explicitly zero appearance inputs remain disabled. Motion remains a weak independent prior in calibrated modes.',
    'weights.need_template': 'Add a template before calibrating weights.',
    'weights.need_position': 'Set a template or correct the current frame before recalibrating weights.',
    'weights.draw_background': 'Draw a background region without the target. Esc cancels region selection.',
    'weights.overlap': 'Background must not overlap the current target. Draw another region.',
    'weights.background_set': 'Background region set. Recalibration uses this region when it can contain the template.',
    'weights.background_auto': 'Automatic surrounding-background evidence selected.',
    'weights.recalculated': 'Weight calibration completed; review the effective percentages and evidence status.',
    'stash.open': 'Open per-video manual drafts and automatic operation-input history. Records persist under the recovery directory. Storing or restoring inputs does not execute an annotation edit.',
    'stash.store_range': 'Store the current explicit ID/Range settings. The draft does not follow later selection changes.',
    'stash.store_endpoints': 'Store the Interpolate A/B or Swap endpoints, including available IDs and source-image geometry. Both frame numbers are required; other incomplete fields remain drafts.',
    'stash.store_segment': 'Store the continuous segment containing the current frame for the active automatic ID or manual trajectory.',
    'stash.start': 'Seek to the first endpoint of the selected draft without applying an edit.',
    'stash.end': 'Seek to the last endpoint of the selected draft without applying an edit.',
    'stash.use_range': 'Restore the stored ID and Range inputs. This releases an exact Filter edit scope; it does not execute an edit.',
    'stash.destination': 'Focused outputs sends to the last focused operation input group. Choose an explicit destination to override it. If the destination has fewer input parts, choose which part to fill.',
    'stash.send': 'Restore the draft in the selected Edit tool without executing its action. Review IDs, ranges and any missing geometry, then press the tool’s action button.',
    'stash.remove': 'Remove only the selected record from this video’s stash. Delete does the same when the list has focus; while editing text, Delete only edits that text.',
    'stash.edit_target': 'Double-click to edit automatic IDs or manual trajectory names. Changing targets clears cached endpoint geometry and the stored All IDs state.',
    'stash.choose_part': '{destination} has fewer identity/text inputs than this record. Choose the part to fill; the other parts remain stored.',
    'stash.edit_range': 'Double-click to edit frame intervals, for example 100-140, 200-220. Changing the range clears cached endpoint geometry and the stored All frames state.',
    'stash.invalid_range': 'Enter at least one valid frame or interval within this video.',
    'stash.sent': '{operation} parameters restored. Review the target tool and press its action button to execute.',
    'stash.need_endpoints': 'Specify both endpoint frame numbers before storing endpoints.',
    'stash.need_segment': 'Select an identity and seek inside one of its continuous segments.',
    'stash.one_target': 'Send to Trajectory requires exactly one existing automatic ID or manual trajectory name.',
    'filter.group': 'All requires every enabled child condition on the same record. Any accepts at least one enabled child. Nested groups combine these rules.',
    'filter.condition': 'Add a condition inside the selected group, or beside the selected condition. Every actual data column is available.',
    'filter.add_group': 'Add an All/Any condition group. Select the group before adding its child conditions.',
    'filter.remove': 'Remove the selected condition or group from the query draft; press Apply to change the preview.',
    'filter.rules': 'Conditions are query drafts until Apply. Rows are tested first; ID statistics are then calculated from the matched rows. Filtering does not delete data or create GAP rows.',
    'filter.field': 'Choose an actual data column or a derived measurement. Missing fields are reported when the query is applied.',
    'filter.operator': 'Choose a controlled comparison. Text matching is literal and case-sensitive. Direction intervals may cross 0 degrees.',
    'filter.value': 'Enter a comparison value. For in/not in, enter comma-separated values; quote values containing commas.',
    'filter.value2': 'Second numeric bound for between/outside. For direction, a first bound larger than the second selects an interval crossing 0 degrees.',
    'filter.enable': 'Preview the accepted query in Current frame, IDs and Selected ID. Column titles turn green only in tables whose contents are reduced. Disable to show all records. This does not change annotation data or the edit scope by itself.',
    'filter.source': 'Query automatic annotation rows, imported manual points, or both. Manual identities and automatic IDs remain distinct.',
    'filter.scope': 'All records uses the complete query source. Current frame or Selected IDs captures the frame or selection when Apply is pressed; playback does not change this scope.',
    'filter.kept': 'Exclude analysis_keep=0 annotation rows before testing conditions. Unchecked includes them in the query and statistics.',
    'filter.apply': 'Apply these conditions in the background. Older results are rejected after data, alignment, scale or camera changes.',
    'filter.clear': 'Disable the query and release the frozen matched-row edit scope. Annotation data is unchanged.',
    'filter.use': 'Freeze the exact matched automatic row UIDs and manual point identities for Delete or Change class. Common ID/Range inputs do not broaden this scope. Press again to release it.',
    'filter.select': 'Select the whole automatic IDs and manual trajectory identities represented by the result. This releases the exact matched-row edit scope.',
    'filter.metrics': 'Configure measurement-only smoothing, units, coordinates and interpolation inclusion. Measure complete continuous source segments before row filtering; a frame condition does not redefine segment endpoints. These options do not change trajectory coordinates.',
    'filter.window': 'Centered moving-average window, 1–1001 frames. One uses original coordinates. Smoothing is used only for measurements and never bridges missing segments.',
    'filter.unit': 'Use pixels or centimeters. Centimeters require a valid Scale calibration in the selected coordinate space. Speed is distance/second, acceleration distance/second squared, curvature inverse distance.',
    'filter.coordinates': 'Source uses original image coordinates. Camera uses the existing stabilization transforms before measuring. Directions use right=0 degrees and up=90 degrees.',
    'filter.include': 'Include interpolated observations in measurements. When excluded, they and the resulting gaps have undefined local measurements.',
    'filter.running': 'Filter running… Waiting for the current data version.',
    'filter.failed': 'Filter error: {error}',
    'filter.matches': 'Matches: {rows}/{total} rows, {ids} identities. Preview only.',
    'filter.inactive': 'Filter disabled. All records are displayed.',
    'filter.exact_scope': 'Filtered rows: {count} frozen records. Delete / Change class use only these records; release with Use matched rows or Select IDs.',
    'filter.normal_scope': 'Exact Filter edit scope released. Edit uses the current ID / Range settings.',
    'filter.unsupported': 'Release Use matched rows before using other Edit tools. Delete and Change class support this exact record scope.',
    'filter.no_targets': 'No frozen target records remain. Apply the query again or release Use matched rows.',
    'filter.confirm': 'Filter {operation}: {rows} annotation row(s), {manual} manual point(s). Only frozen, existing record identities are affected.',
    'filter.camera_required': 'Enable Camera motion with usable anchor observations or loaded camera transforms before measuring in stabilized coordinates.',
    'filter.scale_space': 'Scale calibration and measurement coordinate spaces must match. Choose the matching coordinates or recalibrate Scale.',
    'filter.invalid_window': 'Enter a whole number from 1 to 1001.',
})

FILTER_FIELD_HELP = {
    '@record_type': 'annotation means a formal working annotation row; manual means an imported manual sampling point.',
    '@speed': 'Local speed magnitude, in px/s or cm/s. Missing samples and duplicate times do not provide reliable velocity.',
    '@acceleration': 'Magnitude of the velocity derivative, in px/s squared or cm/s squared; at least three reliable samples are required.',
    '@tangential_acceleration': 'Derivative of speed: positive accelerates, negative brakes. Units are distance/s squared.',
    '@ax': 'Horizontal acceleration, positive to the right, in distance/s squared.',
    '@ay': 'Vertical acceleration, positive upward, in distance/s squared. Stored image Y increases downward.',
    '@direction': 'Local velocity direction: right=0 deg, up=90 deg. Stationary direction is undefined. A between interval may cross 0 deg.',
    '@overall_direction': 'Direction of the complete continuous segment’s net displacement. Closed or nearly stationary segments have no defined net direction.',
    '@displacement': 'Straight-line distance between the complete continuous segment’s endpoints, in px or cm.',
    '@path_length': 'Sum of reliable step lengths within the complete continuous segment, in px or cm. Gaps are not bridged.',
    '@tortuosity': 'Continuous-segment path length divided by net displacement. Undefined when displacement is nearly zero.',
    '@turning_angle': 'Absolute change of direction between incoming and outgoing steps, from 0 to 180 deg. Undefined at endpoints and stationary steps.',
    '@curvature': 'Local planar curvature in inverse px or inverse cm. Undefined at zero speed or with fewer than three samples.',
    '@segment_mean_speed': 'Complete continuous-segment path length divided by its duration. Frame predicates do not redefine these segment endpoints.',
    '@frames': 'Number of distinct matched picture numbers after Rows conditions. Duplicate rows at one frame count once.',
    '@interpolated_frames': 'Distinct matched frames with at least one explicit interpolation/curve-fill source or interpolation flag. detected=0 alone is insufficient.',
    '@interpolation_percent': 'Interpolated distinct matched frames divided by all distinct matched frames, multiplied by 100.',
    '@max_speed': 'Maximum finite local speed among this identity’s matched rows, after Rows conditions.',
    '@median_speed': 'Median finite local speed among this identity’s matched rows, after Rows conditions.',
}


TEXT.update({
    'ids.selecting': 'Selecting IDs ({done}/{total})... Press Escape to cancel the pending selection.',
    'operations.trajectory.soft_move': 'Drag a preview point to deform nearby points by their distance in source-image pixels. The adjacent field is the radius in pixels. Displacement peaks at the picked point and rapidly tapers smoothly to zero; locks, editable boundaries and frame gaps limit propagation. Endpoint drags use ordinary Edit for that gesture. Each drag is one undo step; frame numbers and box sizes stay unchanged.',
    'display.seek_preview': 'Show video-only thumbnails while the main window is active. Idle time preloads up to 256 pinned baseline images; movement immediately shows the nearest cached picture, and slow movement or a short dwell refines the frame. Hold Ctrl over the timeline for the current zoomed/panned picture area; local images are generated on demand and evicted first (at most 64). Frame N means picture identity was verified; other images retain an approximate label. Images are at most 240 × 135 pixels. Both fine-image caches share the 768-image / 72 MiB limit in addition to the baseline. Playback and navigation suspend preloading; new targets interrupt obsolete decoding.',
    'data.display.playback_rate': 'Actual newly presented frames per second and the ratio to the source FPS, measured while No frame drop is selected and this row is visible in the active main window. Repainting the same frame is not counted.',
    'display.seek_preview_width': 'Thumbnail width in logical pixels (80–999); height follows the video aspect ratio. Save with the Others settings group.',
    'seek_preview.loading': 'Loading preview…',
    'seek_preview.approximate': 'Near frame {frame} (approximate)',
    'seek_preview.error': 'Preview decoder: {error}',
    'seek_preview.unavailable': 'Preview unavailable',
    'seek_preview.frame': 'Frame {frame}',
    'ids.selected': 'Selected {count} ID(s).',
    'ids.selection_cancelled': 'Selection canceled; the previous selection is retained.',
    'review.before_save': 'Show the review verification dialog before Save or Save as. After a successful save, confirmed answers are written to the current Boutlist row. Save settings to retain this preference.',
})

TEXT.update({
    'scale.segment_length': 'Measured length of this segment in centimeters. Confirm to use it as calibration evidence; blank clears its length constraint. A suggested value is an estimate from the existing calibration, not an independent measurement.',
    'scale.real_angle': 'Known real angle between these lines, in degrees (0 < angle < 180). Do not substitute the image angle without a physical basis. Blank removes the constraint.',
    'scale.angle_branch': 'Choose which supplementary angle is constrained; verify the displayed arc before entering the known real angle.',
})


TEXT.update({
    'boutlist.external_reload': 'Boutlist changed outside this editor. Reloaded the latest file; requested field updates will continue. Other fields are preserved.',
    'operations.merge.swap_fields': 'Exchange the Target and Source input contents. Target must contain one ID when Merge is applied.',
    'operations.merge.overlap': 'Overlap {index} / {total} · Frames {frames}',
    'operations.merge.goto_overlap': 'Go to the first frame of this overlap without changing the confirmed merge range or closing this dialog.',
    'operations.merge.candidates.direction': 'Follows changes to playback Reverse while this window is open. Choose later frames (Forward) or earlier frames (Backward). Search starts from the selected box at the current frame, using its measured position. Target only controls the final merge destination.',
    'operations.merge.candidates.gap': 'Maximum missing frames between adjacent fragments. Default: 5 frames; 0 permits touching fragments without a missing frame.',
    'operations.merge.candidates.distance': 'Continuity: distance between adjacent endpoint centers divided by the mean box diagonal length. Default: 0.4. Duplicates uses the rectangle width / height instead; its Distance column uses the reference box diagonal.',
    'operations.merge.candidates.area': 'Full rectangle width / height as multiples of the reference box diagonal at each frame. Its center follows that box plus X/Y pixel offsets. Candidate centers must lie inside. This replaces the Continuity distance limit in Duplicates mode.',
    'operations.merge.candidates.select_rows': 'Select every row in this table, including reference rows. Also selects their IDs in the main window; does not change Use checkboxes.',
    'operations.merge.candidates.reference': 'Reference ID selected when this search started. Included for navigation and selection; Use matched frames never deletes or merges this reference row into itself.',
    'operations.merge.candidates.allow_overlap': 'Maximum overlapping frames permitted when proposing an adjacent fragment. The next fragment must extend in the chosen time direction.',
    'operations.merge.candidates.iou': 'Require this minimum intersection-over-union with the original reference box. Turn off to find nearby boxes that do not overlap it.',
    'operations.merge.candidates.offset_x': 'Horizontal search-center offset from the reference box center, in source-video pixels. Positive is right. Follows the reference at each frame; distance is measured from this shifted center.',
    'operations.merge.candidates.offset_y': 'Vertical search-center offset from the reference box center, in source-video pixels. Positive is down. Turn off IoU when finding separate nearby boxes.',
    'operations.merge.changed': 'Annotations changed while choosing overlap rows. Merge was canceled; inspect the updated annotations and try again.',
})

TEXT.update({
    'tracking.setup_hint': 'Choose the Track ID, class, box size and assist. Leave Track ID blank to allocate an unused ID on Start. Finish commits pending annotations; Cancel discards them.',
    'tracking.setup_cancel': 'Close this dialog without starting a tracking session.',
    'tracking.setup_start': 'Use these settings and enter tracking. Existing annotations are changed only by accepted tracking points and Finish.',
    'weights.need_session': 'Start a tracking session to recalibrate the retained templates.',
    'tracking.setup_existing': 'This ID already exists. Starting permits manual corrections to replace its boxes on overlapping frames. Auto pauses before existing positions unless Overwrite is enabled.',
})

INTERPOLATE_HELP = {
    'frame': 'Endpoint frame in the video, inclusive. A and B can be entered in either temporal order.',
    'id': 'Object ID at this endpoint. Use Selected as A/B to copy the current selected annotation.',
    'x': 'Endpoint box center X in source-image pixels.',
    'y': 'Endpoint box center Y in source-image pixels.',
    'w': 'Endpoint box width in source-image pixels; intermediate widths are interpolated.',
    'h': 'Endpoint box height in source-image pixels; intermediate heights are interpolated.',
}
SWAP_HELP = {
    'frame': 'Inclusive endpoint of the identity-swap interval.',
    'a': 'First object identity at this endpoint. Swap exchanges identities without moving boxes.',
    'b': 'Second object identity at this endpoint. Inspect both sides of the interval before applying.',
    'ids': 'Comma-separated result IDs. Exchange uses exactly two. Position supports multiple IDs and needs correctly identified Begin/End anchors.',
}
WINDOW_HELP.update({
    'merge_auto_btn': 'Find nearby same-class fragments, review adjustable gap/distance/overlap limits, then fill candidate IDs without merging.',
    'swap_mode_combo': 'Exchange swaps two identities throughout the interval. Position proposes only confident identity corrections using 2D structure and bidirectional motion continuity.',
    'swap_preview_btn': 'Preview result labels and Changed/Uncertain bands without editing data. Press again to cancel. Uncertain frames are skipped when applying Position.',
    'swap_anchors_btn': 'Add confirmed intermediate anchors or inspect changed and uncertain frames. Double-click a frame to preview it.',
})
WINDOW_HELP.update({
    'decoder_ffmpeg_edit': 'FFmpeg executable for FFmpeg video decoding. A path or an executable available on PATH is accepted.',
    'camera_motion_hud_scale_spin': 'Display scale of the camera-motion control overlay. Stored anchor coordinates are unchanged.',
    'camera_motion_threshold_spin': 'Threshold in source pixels for HUD movement, Estimate keyframes, and robust fitting. Click Threshold to review and remove redundant low-movement anchors.',
})
WINDOW_HELP['camera_motion_threshold_btn'] = WINDOW_HELP['camera_motion_threshold_spin']
for direction in ('before', 'after'):
    WINDOW_HELP[direction + '_start_width_spin'] = 'Trail width near the current frame in display pixels.'
    WINDOW_HELP[direction + '_end_width_spin'] = 'Trail width at the far end in display pixels.'

TEXT.update({
    'types.event_types': 'Valid edits preview immediately. Close keeps them for this session; Cancel or the window close button restores the previous definitions. Save settings (Event types or All) persists them. Internal keys identify stored events; changing a key does not rename existing events. Band: 0 hides the band; 1–3 choose a timeline row. Priority: smaller numbers draw on top; defaults follow type order. Disabled definitions hide their events without deleting them. Colors use #RRGGBB.',
    'types.verify_types': 'Save settings (Boutlist fields or All) activates these definitions. Every enabled definition appears in Verify. Sync is available only after specifying a Boutlist column and updates only an existing mapped column. Disabling a definition preserves stored bout values. Internal fields identify stored values; changing a field does not rename existing values.',
    'types.verify': 'Confirm review to write answers directly to the current Boutlist row.',
    'types.sync': 'Specify a non-empty Boutlist field before enabling synchronization. Only existing mapped columns are updated.',
    'types.up': 'Move the selected definitions up.',
    'types.down': 'Move the selected definitions down.',
    'types.close': 'Keep these event definitions for this session without saving settings.',
    'types.cancel': 'Discard changes made since opening this window or the last Save settings.',
    'types.add': 'Add a definition to the settings draft.',
    'types.delete': 'Remove selected definitions from the draft. Existing events and review answers are retained in the result file.',
})
