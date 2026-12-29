from __future__ import annotations
from app.i18n import tr
from app.constants import PERFORMANCE_DEFAULTS
from app.constants import application_title
from ui.help_text import help_message
from PySide6.QtCore import QEvent
from PySide6.QtCore import QObject
from PySide6.QtCore import QProcess
from PySide6.QtCore import QSettings
from PySide6.QtCore import QThread
from PySide6.QtCore import QTimer
from PySide6.QtCore import Qt
from PySide6.QtCore import Signal
from ui.widgets import QAction
from PySide6.QtGui import QColor
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QAbstractScrollArea
from PySide6.QtWidgets import QApplication
from PySide6.QtWidgets import QHBoxLayout
from PySide6.QtWidgets import QHeaderView
from ui.widgets import QLabel
from ui.widgets import QMainWindow
from PySide6.QtWidgets import QMessageBox
from PySide6.QtWidgets import QProgressBar
from PySide6.QtWidgets import QPushButton
from PySide6.QtWidgets import QSizePolicy
from PySide6.QtWidgets import QSplitter
from PySide6.QtWidgets import QStackedLayout
from ui.widgets import QTabWidget
from ui.widgets import QTableWidget
from PySide6.QtWidgets import QTextEdit
from PySide6.QtWidgets import QVBoxLayout
from PySide6.QtWidgets import QWidget
from collections import OrderedDict
from collections import deque
from concurrent.futures import Future
from concurrent.futures import ThreadPoolExecutor
from ui.export_window import ExportProgressWindow
from matching.manual_binding_model import ManualBindingModel
from matching.manual_track_matching import ManualTrackBundle
from rendering.overlay_data_store import OverlayDataStore
from rendering.overlay_scheduler import OverlayScheduler
from pathlib import Path
from core.reviewer_core import EditCommand
from core.reviewer_core import V5AnnotationSession
from core.reviewer_core import safe_int
from core.session_recovery import DEFAULT_LAYER_CACHE_DIR
from core.session_recovery import DEFAULT_RECOVERY_DIR
from core.session_recovery import LayerDiskCache
from core.session_recovery import SessionRecoveryStore
from core.session_recovery import runtime_path
from rendering.trail_overlay_store import TrailOverlayStore
from typing import Any
from media.video_pts_index import VideoPtsIndex
import cv2
import numpy as np
import pandas as pd
import queue
import threading
import weakref
from app.config import DEFAULT_COMMAND_PANEL_HEIGHT, DEFAULT_INFERENCE_OUTPUT_CONFIG, INFERENCE_RESULTS_DIR, SETTINGS_INI_PATH, collapse_portable_path, ensure_settings_ini, resolve_config_path
from media.mpv import LibMpvOpenGLRenderer, PlaybackState
from ui.data.binding import DataBindingMixin
from ui.data.current_frame import DataCurrent_FrameMixin
from ui.data.display import DataDisplayMixin
from ui.data.history import DataHistoryMixin
from ui.data.ids import DataIdsMixin
from ui.data.manual import DataManualMixin
from ui.data.selected_id import DataSelected_IdMixin
from ui.inference_dialogs import BatchInferenceDialog
from ui.edit_commands import Edit_CommandsMixin
from ui.frame_presenter import Frame_PresenterMixin
from ui.info import InfoMixin
from ui.input import InputMixin
from ui.browse_history import BrowseHistory
from ui.operations.binding import OperationsBindingMixin
from ui.operations.binding_actions import OperationsBinding_ActionsMixin
from ui.operations.camera import OperationsCameraMixin
from ui.operations.inference import OperationsInferenceMixin
from ui.operations.edit import OperationsEditMixin
from ui.operations.file import OperationsFileMixin
from ui.operations.interpolate import OperationsInterpolateMixin
from ui.operations.manual_edit import OperationsManual_EditMixin
from ui.operations.match import OperationsMatchMixin
from ui.operations.metadata import OperationsMetadataMixin
from ui.operations.markers import OperationsMarkersMixin, MarkerPickingFilter
from ui.operations.profiler import OperationsProfilerMixin
from ui.operations.scale import OperationsScaleMixin
from ui.operations.tracking import OperationsTrackingMixin
from ui.operations.trajectory import OperationsTrajectoryMixin
from ui.operations.stash import OperationStashMixin
from ui.operations.filter import OperationsFilterMixin
from ui.overlay import OverlayMixin
from ui.playback import PlaybackMixin
from ui.playback_seek import Playback_SeekMixin
from ui.recovery import RecoveryMixin
from ui.selection import SelectionMixin
from ui.tables import TablesMixin, configure_table_headers
from ui.timeline import TimelineMixin
from ui.tracking_interaction import TrackingCanvasInteraction
from ui.trails import TrailsMixin
from ui.transport import TransportMixin
from ui.video_canvas import ZoomVideoCanvas
from ui.widgets import QLineEdit
from ui.worker_relays import AnnotationSaveGuiRelay, VideoExportGuiRelay
from workers.annotation_save import AnnotationSaveWorker
from workers.decoding import ExactPausedFrameDecoder
from workers.playback_decode import Playback_DecodeMixin
from workers.video_export import VideoExportWorker


from ui.video_area import VideoAreaMixin


from ui.data.boutlist_fields import BoutlistFieldsMixin


class MainWindow(
    OperationsFilterMixin,
    OperationStashMixin,
    BoutlistFieldsMixin,
    VideoAreaMixin,
    DataBindingMixin,
    DataCurrent_FrameMixin,
    DataDisplayMixin,
    DataHistoryMixin,
    DataIdsMixin,
    DataManualMixin,
    DataSelected_IdMixin,
    Edit_CommandsMixin,
    Frame_PresenterMixin,
    InfoMixin,
    InputMixin,
    OperationsBindingMixin,
    OperationsBinding_ActionsMixin,
    OperationsCameraMixin,
    OperationsInferenceMixin,
    OperationsEditMixin,
    OperationsFileMixin,
    OperationsInterpolateMixin,
    OperationsManual_EditMixin,
    OperationsMatchMixin,
    OperationsMetadataMixin,
    OperationsMarkersMixin,
    OperationsProfilerMixin,
    OperationsScaleMixin,
    OperationsTrackingMixin,
    OperationsTrajectoryMixin,
    OverlayMixin,
    PlaybackMixin,
    Playback_SeekMixin,
    RecoveryMixin,
    SelectionMixin,
    TablesMixin,
    TimelineMixin,
    TrailsMixin,
    TransportMixin,
    Playback_DecodeMixin,
    QMainWindow
):
    overlaySnapshotLayerReady = Signal(str, object, int, float)

    overlaySnapshotLayerFailed = Signal(str, int, str)

    exactPausedFrameReady = Signal(int, int, object, str)

    def __init__(self, *, raster_only=False):
        super().__init__()
        self.raster_only = raster_only
        self.decoder_fallback_queue = queue.SimpleQueue()
        self._decoder_fallback_notices = set()
        self.setAcceptDrops(True)
        self.session = V5AnnotationSession()
        from ui.playback_audio import PlaybackAudio
        self.preview_audio = PlaybackAudio(self)
        self._opened_annotation_paths = set()
        self.cap: cv2.VideoCapture | None = None
        self.mpv_gl_renderer: LibMpvOpenGLRenderer | None = None
        self.mpv_available = False
        self.current_frame = 1
        self.last_cap_frame = 0
        self.frame_cache: OrderedDict[int, np.ndarray] = OrderedDict()
        self.frame_cache_limit = 8
        self._boutlist_editors = {}
        self.boutlist_dialog = None
        self.pending_bout_metadata: dict[str, Any] | None = None
        self.selected_boutlist_path: Path | None = None
        self.selected_boutlist_row_index: int | None = None
        self.selected_boutlist_row_snapshot: dict[str, str] | None = None
        ensure_settings_ini()
        from app.settings import OrderedSettings,apply_ui_theme
        self.settings = OrderedSettings(str(SETTINGS_INI_PATH), QSettings.Format.IniFormat)
        self.startup_opengl_mode = str(self.settings.value("decoder/opengl_mode", "auto")).lower()
        self.software_decode_only = raster_only and self.startup_opengl_mode != "qt raster"
        apply_ui_theme(QApplication.instance(),str(self.settings.value('ui/theme','system')))
        from core.class_catalog import load_class_catalog
        self.model_class_names, self.id_class_groups = load_class_catalog(self.settings.fileName())
        self.class_names = tuple(self.model_class_names.values())
        from app.config import platform_settings_template_path
        from core.type_catalog import load_catalog
        template = QSettings(str(platform_settings_template_path()), QSettings.Format.IniFormat)
        from ui.class_catalog import class_palette
        if 'class_colors' not in self.settings.childGroups():
            for key in template.allKeys():
                if key.startswith('class_colors/'):
                    self.settings.setValue(key,template.value(key))
        self.class_colors = class_palette(self.settings)
        self.class_tips={name:str(self.settings.value('class_tips/'+str(number),
            template.value('class_tips/'+str(number),'') if template.value('classes/'+str(number))==name else ''))
            for number,name in self.model_class_names.items()}
        self.event_types = load_catalog(self.settings, 'event_types', template)
        self.marker_types = load_catalog(self.settings, 'marker_types', template)
        self.session.default_marker_types = self.marker_types
        self.verification_types = load_catalog(self.settings, 'verify_types', template)
        if not self.settings.contains('verify_types/_configured'):
            for row in self.verification_types:
                row['column'] = str(self.settings.value('boutlist_fields/'+row['key'], row['column']))
        from app.settings import remove_transient_settings
        remove_transient_settings(self.settings)
        self.save_target_only = False
        self.export_selection = {'range_text': '', 'range_start_end': 0, 'frame_rect': None}
        self.export_hud_positions = {}
        self.export_settings_dialog = None
        # Migrate runtime-directory settings back to their portable textual form.
        # Older builds could persist the fully expanded TEMP/project path, which
        # made settings.ini machine-specific and replaced existing relative paths.
        for key, default_path in (
            ("paths/recovery_dir", DEFAULT_RECOVERY_DIR),
            ("paths/overlay_cache_dir", DEFAULT_LAYER_CACHE_DIR),
        ):
            stored_text = str(self.settings.value(key, collapse_portable_path(default_path)) or "").strip()
            portable_text = collapse_portable_path(runtime_path(stored_text, default_path))
            if portable_text and portable_text != stored_text:
                self.settings.setValue(key, portable_text)
        self.settings.sync()
        self._recovery_restoring = False
        self._recovery_snapshot_pending = False
        self._recovery_generation = 0
        self._recovery_scheduled_generation = 0
        self._recovery_last_reason = ""
        self._recovery_enabled = str(self.settings.value("recovery/enabled", "1")).strip().lower() not in {"0", "false", "no", "off"}
        recovery_dir = runtime_path(
            self.settings.value("paths/recovery_dir", collapse_portable_path(DEFAULT_RECOVERY_DIR)),
            DEFAULT_RECOVERY_DIR,
        )
        self.recovery_store = SessionRecoveryStore(recovery_dir)
        self._recovery_unclean_session = self.recovery_store.begin_session() if self._recovery_enabled else False
        cache_dir = runtime_path(
            self.settings.value("paths/overlay_cache_dir", collapse_portable_path(DEFAULT_LAYER_CACHE_DIR)),
            DEFAULT_LAYER_CACHE_DIR,
        )
        self.idle_layer_cache = LayerDiskCache(
            cache_dir,
            max_entries=max(0, safe_int(self.settings.value("display/idle_layer_cache_frames", "4"), 4) or 0),
            max_mb=max(0, safe_int(self.settings.value("display/idle_layer_cache_mb", PERFORMANCE_DEFAULTS["display/idle_layer_cache_mb"]), PERFORMANCE_DEFAULTS["display/idle_layer_cache_mb"]) or 0),
        )
        self._idle_layer_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="reviewer-idle-raster")
        self._idle_layer_future: Future[tuple[tuple[Any, ...], list[tuple[np.ndarray, np.ndarray, float]]] | None] | None = None
        self._idle_layer_queue: deque[int] = deque()
        self._idle_layer_generation = 0
        packet_cache_mib = max(
            0,
            safe_int(self.settings.value("display/overlay_packet_cache_mib", PERFORMANCE_DEFAULTS["display/overlay_packet_cache_mib"]), PERFORMANCE_DEFAULTS["display/overlay_packet_cache_mib"]) or 0,
        )
        packet_workers = max(
            0,
            safe_int(self.settings.value("display/overlay_packet_workers", "0"), 0) or 0,
        )
        self.overlay_data_store = OverlayDataStore(packet_cache_bytes=packet_cache_mib * 1024 * 1024)
        self.trail_overlay_store = TrailOverlayStore(
            cache_bytes=max(32, packet_cache_mib) * 1024 * 1024
        )
        self.overlay_scheduler = OverlayScheduler(packet_workers, self)
        self.overlay_snapshot_executor = ThreadPoolExecutor(
            max_workers=3,
            thread_name_prefix="overlay-index",
        )
        self.overlay_snapshot_future: Future[Any] | None = None
        self.manual_overlay_snapshot_future: Future[Any] | None = None
        self.trail_overlay_snapshot_future: Future[Any] | None = None
        self.overlay_snapshot_generation = 0
        self.overlay_snapshot_target_revision = -1
        self.overlay_snapshot_build_revision = -1
        self.manual_overlay_snapshot_build_revision = -1
        self.trail_overlay_snapshot_build_revision = -1
        self.overlay_packet_generation = 0
        self.overlay_packet_requested_frame = 0
        self.overlay_packet_context_signature: tuple[Any, ...] | None = None
        self.overlay_packet_last_frame: int | None = None
        self._profiler_last_jit_packet_signature: tuple[Any, ...] | None = None
        self.overlay_gl_error_dialog_active = False
        self.overlay_gl_disabled_for_session = raster_only
        self.video_gl_error_dialog_active = False
        self.overlaySnapshotLayerReady.connect(self.accept_overlay_snapshot_layer)
        self.overlaySnapshotLayerFailed.connect(self.handle_overlay_snapshot_layer_failure)
        self.overlay_scheduler.packetReady.connect(self.accept_overlay_packet)
        self.overlay_scheduler.packetFailed.connect(self.handle_overlay_packet_failure)
        self.overlay_scheduler.metricsReady.connect(self.handle_overlay_scheduler_metrics)
        self.setWindowTitle(tr(application_title()))
        self.resize(
            max(900, safe_int(self.settings.value("ui/window_width", "1660"), 1660) or 1660),
            max(600, safe_int(self.settings.value("ui/window_height", "980"), 980) or 980),
        )
        self.manual_track_path: Path | None = None
        self.manual_metadata: dict[str, Any] = {}
        self.manual_bundle: ManualTrackBundle | None = None
        self.manual_points_by_frame: dict[int, list[dict[str, Any]]] = {}
        self.manual_match_df = pd.DataFrame()
        self.manual_summary_df = pd.DataFrame()
        self.manual_binding_model = ManualBindingModel()
        self._binding_final_uid_hashes_cache_revision = -1
        self._binding_final_uid_hashes_by_frame: dict[int, frozenset[int]] = {}
        self.manual_match_preview_uids: set[str] = set()
        self._manual_match_name_by_uid_cache: dict[str, str] = {}
        self._manual_match_preview_uids_by_frame: dict[int, tuple[str, ...]] = {}
        self._manual_match_preview_revision = 0
        self.manual_match_overrides: dict[tuple[str, int], dict[str, Any]] = {}
        self.active_manual_track_name: str | None = None
        self.active_manual_frame: int | None = None
        self.selected_manual_keys: set[tuple[str, int | None, int | None]] = set()
        self.selected_manual_whole_track_names: set[str] = set()
        self.selection_indicator_prefer_manual = False
        self.manual_undo_stack: list[dict[str, Any]] = []
        self.manual_redo_stack: list[dict[str, Any]] = []
        self.manual_history_entries: list[dict[str, Any]] = []
        self.prior_history_entries: list[dict[str, Any]] = []
        self._history_sequence = 0
        self._history_table_dirty = True
        self._match_linked_auto_ids: set[int] = set()
        self._match_linked_manual_names: set[str] = set()
        self.manual_match_enabled = False
        self.manual_match_preview_active = False
        self._annotation_revision = 0
        self._manual_match_source_revision = -1
        self._match_selection_sync_guard = False
        self._match_binding_pair_locked = False
        self._binding_table_selection_active = False
        self._binding_navigation_refresh_frame: int | None = None
        self._binding_navigation_snapshot: dict[str, Any] | None = None
        self._binding_context_generation = 0
        self._binding_refresh_generation = 0
        self._updating_match_position_controls = False
        self._selected_binding_segment_keys: set[Any] = set()
        self._binding_selection_change_scheduled = False
        self._binding_segments_cache: dict[
            tuple[frozenset[str] | None, int, int, int, int, int],
            list[dict[str, Any]],
        ] = {}
        # Exact Binding-table field source.  It remains authoritative until an
        # explicit edit/selection through another entry point releases it.
        self._match_binding_field_context: dict[str, Any] | None = None
        self._binding_table_action_requests: list[dict[str, Any]] = []
        self._binding_table_action_source_active = False
        self._continuous_change_track_id = None
        self._continuous_change_commands: list[EditCommand] = []
        self._continuous_steps = []
        self._continuous_redo_steps = []
        self._continuous_change_manual_snapshot_saved = False
        self._continuous_change_manual_changed = False
        self._continuous_change_manual_names: set[str] = set()
        self._continuous_change_frames: set[int] = set()
        self._continuous_change_messages: list[str] = []
        self._continuous_draw_preview_by_frame: dict[int, dict[str, float]] = {}
        self._pending_draw_frame: int | None = None
        self.consumed_source_preview_rows_by_frame: dict[int, list[dict[str, Any]]] = {}
        self.manual_candidate_preview_rows_by_frame: dict[
            int,
            list[dict[str, Any]],
        ] = {}
        self.manual_worker_thread: QThread | None = None
        self.manual_worker: QObject | None = None
        self.manual_local_match_thread: QThread | None = None
        self.manual_local_match_worker: QObject | None = None
        self._manual_local_match_generation = 0
        self._manual_local_match_start_revisions: tuple[int, int, int] | None = None
        self._manual_local_match_pending_frames: set[int] = set()
        self._manual_local_match_pending_names: set[str] = set()
        self._manual_local_match_source_revision = -1
        self._manual_local_match_loading = False
        self._manual_prepare_context: tuple[Path, dict[str, Any], bool, bool] | None = None
        self._manual_match_context: dict[str, Any] | None = None
        self._manual_bundle_metadata_key: tuple[Any, ...] | None = None
        self.camera_motion_keyframes: dict[
            int, list[tuple[int, int] | None]
        ] = {}
        self.camera_motion_by_frame: dict[int, dict[str, Any]] = {}
        self._camera_anchor_samples_cache: list[
            tuple[list[int], list[tuple[int, int]]]
        ] = []
        self._camera_interpolator_signature: tuple[Any, ...] | None = None
        self._camera_hud_segments: list[tuple[int, int, dict[str, Any]]] | None = None
        self._camera_anchor_drag_state: dict[str, Any] | None = None
        self._camera_anchor_preview_pending = False
        self.camera_undo_stack: list[dict[str, Any]] = []
        self.camera_redo_stack: list[dict[str, Any]] = []
        self.setting_camera_motion_anchor = False
        self.camera_anchor_count = 1
        self.active_camera_anchor_index = 0
        self.selected_camera_anchor_index: int | None = None
        self._manual_rows_cache_key: tuple[Any, ...] | None = None
        self._manual_rows_cache = pd.DataFrame()
        self.temporary_inference_rows_by_frame: dict[int, list[dict[str, Any]]] = {}
        self.inference_process: QProcess | None = None
        self.inference_control_file: Path | None = None
        self.latest_partial_annotation_path: Path | None = None
        self.last_export_path: Path | None = None
        self.export_thread: QThread | None = None
        self.export_worker: VideoExportWorker | None = None
        self.export_gui_relay: VideoExportGuiRelay | None = None
        self.export_progress_dialog: ExportProgressWindow | None = None
        self.annotation_save_thread: QThread | None = None
        self.annotation_save_worker: AnnotationSaveWorker | None = None
        self.annotation_save_gui_relay: AnnotationSaveGuiRelay | None = None
        self.annotation_save_revision = -1
        self.annotation_save_snapshot_pending = False
        self._undo_focus_snapshots: dict[QWidget, tuple[str, str, dict[str, Any]]] = {}
        self.inference_output_dir = resolve_config_path(self.settings.value("inference/output_dir", DEFAULT_INFERENCE_OUTPUT_CONFIG), INFERENCE_RESULTS_DIR)
        self.batch_dialog: BatchInferenceDialog | None = None
        self.track_table_dirty = True
        self.selected_track_ids: set[int] = set()
        self.selected_uids: set[str] = set()
        self.selection_indicator_target: tuple[float, float] | None = None
        self.selection_indicator_started_at = 0.0
        self._selection_indicator_generation = 0
        self._selection_indicator_frame: int | None = None
        self._table_added_selection: dict[int, dict[str, Any]] = {}
        self.active_track_id: int | None = None
        self.active_uid: str | None = None
        self.hive_selected = False
        self.frame_sort_section: int | None = None
        self.frame_sort_order = Qt.SortOrder.AscendingOrder
        self.track_sort_section: int | None = None
        self.track_sort_order = Qt.SortOrder.AscendingOrder
        self._table_updating = False
        self._ui_geometry_guard = False
        self.swap_a: dict[str, Any] | None = None
        self.swap_b: dict[str, Any] | None = None
        self.operation_label = QLabel(tr("No edits"))
        self.processing_label = QLabel(tr("Processing..."))
        self.processing_bar = QProgressBar()
        self.processing_bar.setRange(0, 0)
        self.processing_bar.setFixedWidth(120)
        self.processing_label.hide()
        self.processing_bar.hide()
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self.advance_playback)
        self.mpv_gl_correct_speed_warmup_timer = QTimer(self)
        self.mpv_gl_correct_speed_warmup_timer.setSingleShot(True)
        self.mpv_gl_correct_speed_warmup_timer.timeout.connect(
            self.finish_mpv_gl_correct_speed_warmup
        )
        self.mpv_gl_correct_speed_warmup_frame: int | None = None
        self.mpv_gl_correct_speed_warmup_deadline = 0.0
        self.mpv_gl_correct_speed_snapshot_deadline = 0.0
        self.mpv_gl_correct_speed_packet_wait_s = 0.75
        self.mpv_gl_correct_speed_warmup_primed = False
        self.mpv_gl_correct_speed_warmup_draw_serial = 0
        self.mpv_gl_correct_speed_warmup_generation = 0
        self.mpv_gl_correct_speed_warmup_required_frames: set[int] = set()
        self.mpv_gl_correct_speed_session_primed = False
        self.mpv_gl_correct_speed_prime_key: tuple[Any, ...] | None = None
        self.mpv_gl_correct_speed_health_check_at = 0.0
        self.mpv_gl_resources_primed = False
        self.camera_anchor_preview_timer = QTimer(self)
        self.camera_anchor_preview_timer.setSingleShot(True)
        self.camera_anchor_preview_timer.timeout.connect(
            self.refresh_camera_anchor_drag_preview
        )
        self.playback_state = PlaybackState.PAUSED
        self.play_start_time = 0.0
        self.play_start_frame = 1
        self.play_last_target = 1
        self.play_next_due_time = 0.0
        self.decode_queue_limit = max(12, safe_int(self.settings.value("playback/decode_queue_frames", PERFORMANCE_DEFAULTS["playback/decode_queue_frames"]), PERFORMANCE_DEFAULTS["playback/decode_queue_frames"]) or PERFORMANCE_DEFAULTS["playback/decode_queue_frames"])
        self.decode_buffer_limit = max(self.decode_queue_limit, safe_int(self.settings.value("playback/decode_buffer_frames", PERFORMANCE_DEFAULTS["playback/decode_buffer_frames"]), PERFORMANCE_DEFAULTS["playback/decode_buffer_frames"]) or PERFORMANCE_DEFAULTS["playback/decode_buffer_frames"])
        self.decode_queue: queue.Queue[tuple[int, np.ndarray]] = queue.Queue(maxsize=self.decode_queue_limit)
        self.decode_stop = threading.Event()
        self.decode_thread: threading.Thread | None = None
        self.decode_start_frame = 1
        self.decode_last_frame = 0
        self.decode_error_message = ""
        self.decode_error_reported = False
        self.decoded_frame_buffer: OrderedDict[int, np.ndarray] = OrderedDict()
        self.pending_seek_frame: int | None = None
        self.timeline_seek_resume_intent: bool | None = None
        self.seek_preview_timer = QTimer(self)
        self.seek_preview_timer.setSingleShot(True)
        self.seek_preview_timer.timeout.connect(self.apply_pending_seek_frame)
        self.mpv_gl_pending_frame: int | None = None
        self.mpv_gl_pending_update_panels = True
        self.mpv_gl_seek_origin_frame: int | None = None
        self.mpv_gl_queued_frame: int | None = None
        self.mpv_gl_queued_update_panels = True
        self._exact_step_in_flight = False
        self._queued_step_size = 1
        self.mpv_gl_step_timer = QTimer(self)
        self.mpv_gl_step_timer.setSingleShot(True)
        self.mpv_gl_step_timer.timeout.connect(self.flush_mpv_gl_step)
        self.mpv_gl_seek_generation = 0
        self.mpv_gl_seek_deadline = 0.0
        self.mpv_gl_seek_retries = 0
        self.mpv_gl_seek_frame_corrections = 0
        self.mpv_gl_seek_last_correction_at = 0.0
        self.mpv_gl_pending_is_step = False
        self.mpv_gl_pending_relative_step = False
        self.mpv_gl_pending_commit_scheduled = False
        self.mpv_gl_pending_started_at = 0.0
        self.mpv_gl_pending_ready_serial = 0
        self.mpv_gl_pending_render_seen = False
        self.mpv_gl_pending_stage_requested = False
        self.mpv_gl_pending_stage_serial = 0
        self.mpv_gl_pending_stage_token = 0
        self.mpv_gl_pending_final_state: PlaybackState | None = None
        self.mpv_gl_pending_return_state = PlaybackState.PAUSED
        self.mpv_gl_committed_frame = 1
        self.exact_paused_generation = 0
        self.exact_paused_pending_frame: int | None = None
        self.exact_paused_update_panels = True
        self.exact_paused_return_state = PlaybackState.PAUSED
        self.exact_paused_fallback_generation: int | None = None
        self.exact_paused_decoder = ExactPausedFrameDecoder(
            lambda generation, frame_id, frame, error: self.exactPausedFrameReady.emit(
                int(generation), int(frame_id), frame, str(error)
            )
        )
        self.exactPausedFrameReady.connect(self.handle_exact_paused_frame_ready, Qt.ConnectionType.QueuedConnection)
        self.mpv_gl_present_generation = 0
        self.mpv_gl_live_stage_token = 0
        self.mpv_gl_live_stage_frame: int | None = None
        self.mpv_gl_resume_after_seek = False
        self.mpv_gl_last_live_sync_at = 0.0
        self.mpv_gl_last_calibration_at = 0.0
        self.mpv_gl_sync_mismatch_frame: int | None = None
        self.mpv_gl_sync_mismatch_count = 0
        self.mpv_gl_seek_poll_timer = QTimer(self)
        self.mpv_gl_seek_poll_timer.setInterval(20)
        self.mpv_gl_seek_poll_timer.timeout.connect(self.poll_mpv_gl_seek_completion)
        self.video_pts_index: VideoPtsIndex | None = None
        self.video_pts_generation = 0
        self.video_pts_future_generation = 0
        self.video_pts_future: Future[VideoPtsIndex] | None = None
        self.video_pts_build_started_at = 0.0
        self.video_pts_poll_timer = QTimer(self)
        self.video_pts_poll_timer.setInterval(80)
        self.video_pts_poll_timer.timeout.connect(self.poll_video_pts_index)
        self.canvas_pick = None
        self.picking_marker_key = None
        self._marker_draft = None
        self._marker_origin_preview = None
        self.picking_avoid_color = False
        self.anchor_a: dict[str, Any] | None = None
        self.anchor_b: dict[str, Any] | None = None
        self.pending_draw_box: dict[str, float] | None = None
        self.pending_draw_context: str | None = None
        self.id_pick_mode = False
        self.id_pick_first: dict[str, Any] | None = None
        self._id_text_guard = False
        self._id_input_user_owned = False
        self._id_input_user_auto_ids: set[int] = set()
        self._id_input_user_manual_names: set[str] = set()
        self.persistent_trail_ids: set[int] = set()
        self.trail_start_color = QColor(255, 255, 0)
        self.trail_end_color = QColor(140, 70, 0)
        self._vector_trail_points_cache_key: tuple[Any, ...] | None = None
        self._vector_trail_points_cache: dict[str, Any] = {}
        self._vector_trails_frame_cache_key: tuple[Any, ...] | None = None
        self._vector_trails_frame_cache: list[dict[str, Any]] = []
        self._vector_trails_lru_cache: OrderedDict[tuple[Any, ...], list[dict[str, Any]]] = OrderedDict()
        self._vector_trail_prefetch_generation = 0
        self._vector_trail_prefetch_queue: deque[int] = deque()
        self._preview_trail_layer_cache_key: tuple[Any, ...] | None = None
        self._preview_trail_layer_cache: list[tuple[np.ndarray, np.ndarray, float]] = []
        self._gpu_preview_error_reported = False
        self.id_color_overrides: dict[int, tuple[int, int, int]] = {}
        self.manual_id_color_overrides: dict[str, tuple[int, int, int]] = {}
        self.last_id_color_button_color: QColor | None = None
        self.history_expanded_rows: set[int] = set()
        self._range_guard = False
        self._loading_depth = 0
        self._registered_table_widgets: dict[str, weakref.ReferenceType[QTableWidget]] = {}
        self._pending_table_widths: dict[str, list[int]] = {}
        # Scale-edit state belongs to MainWindow (not ZoomVideoCanvas).  Keeping
        # it initialized before _build_ui() is essential because the Markers/
        # Scale widgets call update_marker_table() while the UI is being built.
        self.scale_edit_active = False
        self.scale_edit_baseline: Any = None
        self.scale_pending_bars: list[dict[str, Any]] = []
        self.scale_pending_constraints: list[dict[str, Any]] = []
        self._excluded_scale_ids: set[str] = set()
        self.scale_pending_space = "source"
        self.scale_selected_point: tuple[int, int] | None = None
        self.scale_selected_lines: list[int] = []
        self.scale_text_user_dirty = False
        self.scale_segment_editor: QWidget | None = None
        self.scale_segment_length_edit: QLineEdit | None = None
        self.scale_segment_editor_target: tuple[int, int] | None = None
        self.scale_angle_editor: QWidget | None = None
        self.scale_angle_edit: QLineEdit | None = None
        self.scale_angle_editor_pair: tuple[int, int] | None = None
        self.scale_angle_branch = 0
        self.scale_angle_display_overlays: list[dict[str, Any]] = []
        self._scale_drag_active = False
        self._closing = False
        self._build_ui()
        self.session._saved_project_state = self.capture_project_state(frozen=True)
        self._scale_drag_preview_timer = QTimer(self)
        self._scale_drag_preview_timer.setSingleShot(True)
        self._scale_drag_preview_timer.setInterval(40)
        self._scale_drag_preview_timer.timeout.connect(self.refresh_scale_drag_preview)
        self.initialize_table_features()
        self.browse_history = BrowseHistory(self)
        self.canvas.draw_marker_arrows = self.draw_marker_arrows
        self.marker_picking_filter = MarkerPickingFilter(self)
        QApplication.instance().installEventFilter(self.marker_picking_filter)
        from ui.export_crop import ExportCropController
        self.export_crop_controller = ExportCropController(self)
        self.canvas.export_crop_controller = self.export_crop_controller
        self._build_actions()
        self.install_button_focus_fix()
        self.trail_prefetch_timer = QTimer(self)
        self.trail_prefetch_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.trail_prefetch_timer.setInterval(0)
        self.trail_prefetch_timer.timeout.connect(self.process_vector_trail_prefetch)
        self.idle_layer_timer = QTimer(self)
        self.idle_layer_timer.setInterval(120)
        self.idle_layer_timer.timeout.connect(self.process_idle_layer_cache)
        self.recovery_timer = QTimer(self)
        self.recovery_timer.setInterval(150_000)
        self.recovery_timer.timeout.connect(lambda: self.flush_recovery_snapshot("periodic"))
        self.recovery_debounce_timer = QTimer(self)
        self.recovery_debounce_timer.setSingleShot(True)
        # Recovery payload assembly still has to take a consistent in-memory
        # snapshot before the incremental writer can run in its worker.  Do
        # that only after a real idle period instead of interrupting active
        # Binding/Edit work five seconds after every operation.
        self.recovery_debounce_timer.setInterval(30_000)
        self.recovery_debounce_timer.timeout.connect(lambda: self.flush_recovery_snapshot("debounced"))
        if self._recovery_enabled:
            self.recovery_timer.start()
            QTimer.singleShot(350, self.offer_crash_recovery)
        self.trail_shader_changed()
        from ui.help_text import install_window_help
        install_window_help(self)
        self.initialize_settings_save_state()
        self.initialize_operation_inputs()

    def _build_ui(self) -> None:
        self._build_video_area()
        # The requested right-panel width may leave only a narrow video area.
        self.canvas.setMinimumWidth(0)
        self.video_container.setMinimumWidth(0)

        right = self._build_right_panel()
        right.setMinimumWidth(80)
        right.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(self.video_container)
        splitter.addWidget(right)
        self.main_splitter = splitter
        splitter.installEventFilter(self)
        splitter.splitterMoved.connect(self.remember_right_panel_width)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 0)
        splitter.setCollapsible(1, False)
        splitter.setHandleWidth(2)
        right_width = max(80, safe_int(self.settings.value("ui/right_panel_width", "550"), 550) or 550)
        splitter.setSizes([max(0, self.width() - right_width - splitter.handleWidth()), right_width])
        QTimer.singleShot(0, self.apply_right_panel_width)

        central = QWidget()
        central.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(splitter, 1)
        layout.addWidget(self._build_controls())
        self.setCentralWidget(central)
        self.loading_label = QLabel(tr("Loading..."), self)
        self.loading_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.loading_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.loading_label.setStyleSheet("background: rgba(0, 0, 0, 210); color: white; font-size: 24px; font-weight: 700; padding: 8px 24px; border-radius: 4px;")
        self.loading_label.hide()
        self.update_loading_label_geometry()
        self.statusBar().showMessage(tr("Ready"))
        self.statusBar().setContentsMargins(8, 0, 8, 0)
        self.statusBar().addPermanentWidget(self.processing_label)
        self.statusBar().addPermanentWidget(self.processing_bar)
        self.index_retry_btn = QPushButton(tr("Retry indexing"))
        self.index_retry_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.index_retry_btn.clicked.connect(lambda: self.start_video_pts_index_build(
            self.session.video_path, retry=True) if self.session.video_path else None)
        self.index_retry_btn.hide()
        self.statusBar().addPermanentWidget(self.index_retry_btn)
        self.statusBar().addPermanentWidget(self.mouse_label)

    def update_loading_label_geometry(self) -> None:
        if not hasattr(self, "loading_label"):
            return
        metrics = self.loading_label.fontMetrics()
        width = max(320, metrics.horizontalAdvance(self.loading_label.text()) + 72)
        height = max(48, metrics.height() + 22)
        self.loading_label.setGeometry(max(8, (self.width() - width) // 2), 8, width, height)
        if self.loading_label.isVisible():
            self.loading_label.raise_()

    def begin_loading(self, text: str = "Loading...", *, prominent=False) -> None:
        self._loading_depth += 1
        if not hasattr(self,'_loading_messages'):self._loading_messages=[]
        self._loading_messages.append((text,prominent))
        self.refresh_loading_progress()
        QApplication.processEvents()

    def end_loading(self) -> None:
        self._loading_depth = max(0, int(self._loading_depth) - 1)
        if getattr(self,'_loading_messages',[]):self._loading_messages.pop()
        self.refresh_loading_progress()
        QApplication.processEvents()

    def refresh_loading_progress(self):
        messages=getattr(self,'_loading_messages',[])
        self.set_background_progress('loading',((messages[-1][0] if messages else None)))
        prominent=[text for text,show in messages if show]
        if hasattr(self,'loading_label'):
            self.loading_label.setVisible(bool(prominent))
            if prominent:
                self.loading_label.setText(tr(prominent[-1]));self.update_loading_label_geometry();self.loading_label.raise_()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self.present_pending_geometry_review()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.update_loading_label_geometry()

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange and not self.isMinimized():
            # Windows can restore a maximized QMainWindow before the splitter and
            # QOpenGLWidget have consumed their final geometry. Re-activating the
            # layout removes stale black margins without rebuilding frame data.
            QTimer.singleShot(0, self.refresh_layout_after_restore)
            QTimer.singleShot(60, self.refresh_layout_after_restore)

    def refresh_layout_after_restore(self) -> None:
        central = self.centralWidget()
        if central is not None:
            layout = central.layout()
            if layout is not None:
                layout.invalidate()
                layout.activate()
            central.updateGeometry()
            central.update()
        if hasattr(self, "main_splitter"):
            self.main_splitter.updateGeometry()
            self.main_splitter.update()
        if hasattr(self, "canvas"):
            self.canvas.updateGeometry()
            self.canvas.update()
        self.update_loading_label_geometry()

    def _build_right_panel(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(1, 0, 3, 0)
        layout.setSpacing(0)

        info_split = self._build_information_area()
        self.right_vertical_splitter = QSplitter(Qt.Orientation.Vertical)
        self.right_vertical_splitter.addWidget(info_split)

        self.tabs = QTabWidget()
        self._build_current_frame_tab()
        self._build_selected_id_tab()
        self._build_ids_tab()
        self.manual_table_widget = self._build_manual_traj_tab()
        self.tabs.addTab(self.current_frame_splitter, tr("Current frame"))
        self.tabs.addTab(self.ids_table_widget, tr("IDs"))
        self.tabs.addTab(self.track_table_widget, tr("Selected ID"))
        self.tabs.addTab(self.manual_table_widget, tr("Manual traj"))
        self.tabs.addTab(self._build_display_settings_tab(), tr("Display"))
        self.tabs.addTab(self._build_history_tab(), tr("History"))
        self.tabs.currentChanged.connect(self.tab_changed)
        lower_panel = QWidget()
        lower_layout = QVBoxLayout(lower_panel)
        lower_layout.setContentsMargins(0, 0, 0, 0)
        lower_layout.addWidget(self.tabs, 2)
        lower_layout.addWidget(self._build_command_panel())
        from ui.pose_endpoints import PoseEndpoints
        self.pose_endpoints = PoseEndpoints(self)
        lower_layout.addWidget(self.pose_endpoints)
        self.right_vertical_splitter.addWidget(lower_panel)
        info_height = max(80, safe_int(self.settings.value("ui/info_panel_height", "240"), 240) or 240)
        self.right_vertical_splitter.setSizes([info_height, max(300, self.height() - info_height - 120)])
        layout.addWidget(self.right_vertical_splitter, 1)
        return panel

    def _build_command_panel(self) -> QWidget:
        tabs = QTabWidget()
        tabs.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.command_mode_tabs = tabs
        tabs.currentChanged.connect(self.command_mode_changed)
        self.edit_tab_widget = self._build_edit_panel()
        tabs.addTab(self.edit_tab_widget, tr("Edit"))
        self.filter_tab_widget = self._build_filter_panel()
        from ui.tracking_controller import TrackingController
        self.tracking_controller = TrackingController(self, self._build_tracking_panel())
        self.tracking_input = TrackingCanvasInteraction(self)
        self.connect_tracking_controls()
        tabs.addTab(self.tracking_controller.panel, tr("Tracking"))
        tabs.addTab(self._build_inference_panel(), tr("Inference"))
        self.match_tab_widget = self._build_match_panel()
        tabs.addTab(self.match_tab_widget, tr("Match"))
        self.calibrate_tab_widget = QTabWidget()
        self.scale_tab_widget = self._build_scale_panel()
        from ui.scale_draft import ScaleDraftController
        from ui.scale_panel import ScaleAreaPicker
        self.scale_draft = ScaleDraftController(self)
        self.scale_area_picker = ScaleAreaPicker(self)
        self.camera_tab_widget = self._build_camera_motion_panel()
        self.calibrate_tab_widget.addTab(self.scale_tab_widget, tr("Scale"))
        self.calibrate_tab_widget.addTab(self.camera_tab_widget, tr("Camera"))
        from ui.region_panel import RegionPanel
        from ui.pose_panel import PosePanel
        self.region_panel = RegionPanel(self)
        self.pose_panel = PosePanel(self)
        self.calibrate_tab_widget.addTab(self.region_panel, tr("ROI"))
        self.edit_tabs.insertTab(1, self.pose_panel, tr("Pose"))
        self.canvas.region_panel = self.region_panel
        self.canvas.pose_panel = self.pose_panel
        self.calibrate_tab_widget.setCornerWidget(self.scale_review_header, Qt.Corner.TopRightCorner)
        self.camera_review_header.hide()
        self.calibrate_tab_widget.currentChanged.connect(self.calibrate_page_changed)
        tabs.insertTab(1, self.calibrate_tab_widget, tr("Calibrate"))
        tabs.addTab(self.filter_tab_widget, tr("Filter"))
        for control in [
            self.camera_motion_enable_check,
            self.camera_motion_marker_check,
            self.camera_motion_hud_check,
        ]:
            control.toggled.connect(lambda _checked=False: self.update_file_panel())
        self.file_tab_widget = self._build_file_panel()
        tabs.addTab(self.file_tab_widget, tr("File"))
        tabs.addTab(self._build_profiler_panel(), tr("Profiler"))
        from ui.filter_controller import FilterController
        self.filter_controller = FilterController(self)
        try:
            height = int(str(self.settings.value("ui/command_panel_height",DEFAULT_COMMAND_PANEL_HEIGHT)).strip())
        except (TypeError,ValueError):
            height = DEFAULT_COMMAND_PANEL_HEIGHT
        if not 0 < height <= tabs.maximumHeight():
            height = DEFAULT_COMMAND_PANEL_HEIGHT
        tabs.setFixedHeight(height)
        return tabs

    def _build_actions(self) -> None:
        for text, shortcut, callback in [
            ("Open", "Ctrl+O", self.open_annotation_dialog),
            ("Save", "Ctrl+S", self.save_current_annotations),
            ("Save as", "Ctrl+Shift+S", self.save_annotations_as),
            ("Undo", "Ctrl+Z", self.undo),
            ("Redo", "Ctrl+Y", self.redo),
            ("Switch language", "Alt+L", self.cycle_ui_language),
            ("Switch theme", "Alt+T", self.cycle_ui_theme),
        ]:
            action = QAction(tr(text), self)
            action.setShortcut(QKeySequence(shortcut))
            action.triggered.connect(callback)
            self.addAction(action)

    def install_button_focus_fix(self) -> None:
        from PySide6.QtWidgets import QAbstractButton
        from ui.widgets import QComboBox
        from ui.input import PlaybackFocusFilter
        for button in self.findChildren(QAbstractButton):
            if button.window() is self:
                button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                button.clicked.connect(lambda _checked=False: QTimer.singleShot(0,self.focus_playback))
        for combo in self.findChildren(QComboBox):
            if combo.window() is self:
                if not combo.isEditable():
                    combo.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                combo.activated.connect(lambda _index: QTimer.singleShot(0,self.focus_playback))
        self.playback_focus_filter=PlaybackFocusFilter(self)
        QApplication.instance().installEventFilter(self.playback_focus_filter)
        if self.playback_speed()!=1.:
            self._last_nonunit_speed=self.playback_speed()
        for table in self.findChildren(QTableWidget):
            configure_table_headers(table)
        self.canvas.setFocus()

    def tab_changed(self, *_args) -> None:
        if (
            hasattr(self, "current_frame_splitter")
            and self.tabs.currentWidget() is self.current_frame_splitter
        ):
            self.update_frame_table()
        if hasattr(self, "ids_table_widget") and self.tabs.currentWidget() is self.ids_table_widget:
            self.update_ids_table()
        if self.tabs.currentWidget() is self.track_table_widget and self.track_table_dirty:
            self.update_track_table()
        if hasattr(self, "manual_table_widget") and self.tabs.currentWidget() is self.manual_table_widget:
            # A tab switch changes only the current-frame projection and focus.
            # Match/Edit/Bind commits rebuild the expensive per-track summary.
            self.update_manual_frame_table()
            self.update_manual_binding_table()
        if hasattr(self, "history_table") and self.tabs.currentWidget() is self.history_table.parentWidget():
            self.update_history_table()
        self.update_marker_table()
        if self.info_events_page_active():
            self.update_info_events_table()

    def edit_page_changed(self, _index: int) -> None:
        self.end_canvas_pick()
        if hasattr(self,'pose_endpoints'):
            self.pose_endpoints.refresh()
        if self.picking_marker_key and self.edit_tabs.currentWidget() is not self.markers_tab_widget:
            self.clear_marker_draft()
        if hasattr(self, 'tracking_controller'):
            if self.edit_tabs.currentWidget() is self.trajectory_panel:
                self.update_trajectory_controls()
            else:
                self.update_pose_trajectory()
        self.canvas.update()
        self.update_slider_marks()
        self.update_marker_table()
        self.refresh_scale_bar_overlay()
        if self.info_events_page_active():
            self.update_info_events_table()
            self.update_info_event_focus(center=True, force_center=True)

    def show_calibration_page(self, page: QWidget) -> None:
        self.calibrate_tab_widget.setCurrentWidget(page)
        self.command_mode_tabs.setCurrentWidget(self.calibrate_tab_widget)

    def calibrate_page_changed(self, _index: int) -> None:
        camera = self.calibrate_tab_widget.currentWidget() is self.camera_tab_widget
        header = self.camera_review_header if camera else self.scale_review_header
        self.calibrate_tab_widget.setCornerWidget(header, Qt.Corner.TopRightCorner)
        header.setVisible(self.calibrate_tab_widget.currentWidget() is not self.region_panel)
        self.canvas.update()
        if camera:
            self.scale_draw_btn.setChecked(False)
        if self.command_mode_tabs.currentWidget() is self.calibrate_tab_widget:
            self.command_mode_changed(self.command_mode_tabs.currentIndex())

    def command_mode_changed(self, _index: int) -> None:
        if hasattr(self,'pose_endpoints'):
            self.pose_endpoints.refresh()
        if hasattr(self, 'scale_draw_btn') and not self.scale_calibration_page_visible():
            self.scale_draw_btn.setChecked(False)
        if self.command_mode_tabs.currentWidget() is not self.edit_tab_widget:
            self.end_canvas_pick()
        if self.picking_marker_key and self.command_mode_tabs.currentWidget() is not self.edit_tab_widget:
            self.clear_marker_draft()
        # Entering a tab is navigation. Only an idle window can start a
        # tracking submission as a side effect of leaving its tab.
        if hasattr(self, "tracking_controller") and not self.annotation_commit_busy():
            if self.command_mode_tabs.currentWidget() is self.tracking_controller.panel:
                self.tracking_controller.refresh_choices()
            elif (self.command_mode_tabs.currentWidget() in (self.edit_tab_widget, self.filter_tab_widget)
                  or self.scale_calibration_page_visible()
                  or (self.tracking_controller.camera_anchor is not None and self.camera_page_active())):
                self.tracking_controller.pause()
            elif not self.tracking_controller.finish():
                self.command_mode_tabs.setCurrentWidget(self.tracking_controller.panel)
                return
        self._match_binding_pair_locked = False
        if hasattr(self,'filter_tab_widget') and self.command_mode_tabs.currentWidget() is self.filter_tab_widget:
            self.refresh_filter_fields()
        if self.match_page_active():
            self._match_linked_auto_ids.clear()
            self._match_linked_manual_names.clear()
            self.set_selection_id_edit_text()
            self.update_manual_binding_table()
        if self.camera_page_active():
            self.sync_camera_motion_table_current_key(center=True)
        file_page = self.command_mode_tabs.currentWidget() is getattr(self, 'file_tab_widget', None)
        if (file_page != getattr(self, '_file_page_visible', False) and self.canvas.gl_overlay_enabled
                and (self.selected_uids or self.selected_track_ids or self.selected_manual_keys)):
            self.show_frame(self.current_frame, update_panels=False)
        self._file_page_visible = file_page
        self.canvas.update()
        if file_page:
            self.update_file_panel()
        self.update_slider_marks()
        self.update_marker_table()
        self.refresh_scale_bar_overlay()
        if self.info_events_page_active():
            self.update_info_events_table()
            self.update_info_event_focus(center=True, force_center=True)

    def closeEvent(self, event) -> None:  # noqa: N802
        script = getattr(self, 'script_dialog', None)
        clip = getattr(self, 'clip_dialog', None)
        if clip is not None and clip.busy:
            clip.reject()
            event.ignore()
            return
        if script is not None and script.worker is not None:
            script.reject()
            event.ignore()
            return
        if getattr(self, '_processing_depth', 0) or getattr(self, 'annotation_save_snapshot_pending', False):
            event.ignore()
            return
        if not self.finish_tracking():
            event.ignore()
            return
        batch = getattr(self, "batch_dialog", None)
        if batch is not None and batch.active_processes:
            QMessageBox.information(self, tr("Batch still running"), tr("Stop or finish active batch tasks before exiting. Closing the batch window only hides it; tasks continue."))
            event.ignore()
            return
        if self.annotation_save_thread is not None:
            QMessageBox.information(
                self,
                tr("Save running"),
                tr("Wait for the annotation database save to finish before closing."),
            )
            event.ignore()
            return
        self.remember_project_display_styles()
        saved_path = getattr(self.session, 'last_saved_path', None)
        missing_saved_file = bool(saved_path and not Path(saved_path).is_file())
        if missing_saved_file and not self.session.dirty:
            self.session.invalidate_incremental_save()
        if self.session.dirty:
            answer = QMessageBox.question(
                self,
                tr("Unsaved edits"),
                tr(help_message('file.missing_before_close', path=saved_path) if missing_saved_file else
                "There are unsaved annotation edits. Save before exiting?"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Yes,
            )
            if answer == QMessageBox.StandardButton.Cancel:
                event.ignore()
                return
            if answer == QMessageBox.StandardButton.Yes:
                self.save_current_annotations()
                if self.session.dirty:
                    event.ignore()
                    return
        if self.export_worker is not None and self.export_thread is not None and self.export_thread.isRunning():
            try:
                self.export_worker.cancel()
            except Exception:
                pass
        if self.inference_control_file is not None:
            try:
                self.inference_control_file.write_text("stop", encoding="utf-8")
            except Exception:
                pass
        if self.inference_process is not None and self.inference_process.state() != QProcess.ProcessState.NotRunning:
            try:
                self.inference_process.kill()
            except Exception:
                pass
        if self.boutlist_dialog is not None and not self.boutlist_dialog.flush_editor():
            event.ignore()
            return
        if self.ai_dialog is not None:
            self.ai_dialog.close()
        if self.mcp_dialog is not None:
            self.mcp_dialog.bridge.stop()
            self.mcp_dialog.refresh()
            self.mcp_dialog.close()
        for dialog in (script, clip):
            if dialog is not None:
                dialog.close()
        if self.boutlist_dialog is not None:
            self.boutlist_dialog.close()
            self.boutlist_dialog.deleteLater()
            self.boutlist_dialog = None
        QApplication.instance().removeEventFilter(self.browse_history)
        if self.export_settings_dialog is not None:
            self.export_settings_dialog.reject()
        QApplication.instance().removeEventFilter(self.marker_picking_filter)
        QApplication.instance().removeEventFilter(self.playback_focus_filter)
        QApplication.instance().removeEventFilter(self.export_crop_controller)
        self.operation_input_history.flush()
        self.operation_stash.close()
        self._closing = True
        self.pose_panel.detach()
        self.scale_draft.close()
        self.stop_video_index()
        if hasattr(self,'seek_thumbnail'):
            self.seek_thumbnail.close()
        job=getattr(self,'_active_document_load',None)
        if job is not None:
            self._document_load_generation=getattr(self,'_document_load_generation',0)+1
            job.cancel()
        self.filter_controller.close()
        self.inference_ui.close()
        from core.annotation_store import finalize_result
        opened = self._opened_annotation_paths | {self.session.annotation_path, self.session.last_saved_path}
        for path in (Path(value) for value in opened if value):
            if any(path.with_name(path.name + suffix).exists() for suffix in ('-wal', '-shm')):
                finalize_result(path)
        self._trajectory_smooth_timer.stop()
        QApplication.instance().removeEventFilter(self.tracking_input)
        self._tracking_overlay_refresh.stop()
        self.overlay_snapshot_generation += 1
        self.stop_decode_worker()
        self.stop_mpv_gl_player()
        if hasattr(self, "exact_paused_decoder"):
            if hasattr(self, "tracking_controller"):
                self.tracking_controller.shutdown()
            self.exact_paused_decoder.close()
        if self.cap is not None:
            self.cap.release()
            self.cap = None
        if hasattr(self, "recovery_timer"):
            self.recovery_timer.stop()
        if hasattr(self, "idle_layer_timer"):
            self.idle_layer_timer.stop()
        if hasattr(self, "_idle_layer_executor"):
            self._idle_layer_executor.shutdown(wait=False, cancel_futures=False)
        if hasattr(self, 'overlay_scheduler'):
            self.overlay_scheduler.close(wait=False)
        if hasattr(self, "overlay_snapshot_executor"):
            self.overlay_snapshot_executor.shutdown(wait=False, cancel_futures=True)
        if hasattr(self, "video_pts_poll_timer"):
            self.video_pts_poll_timer.stop()
        if not self.raster_only and hasattr(self, "canvas") and hasattr(self.canvas, 'gl_overlay_renderer'):
            try:
                self.canvas.makeCurrent()
                self.canvas.gl_overlay_renderer.destroy()
                self.canvas.gl_tracking_renderer.destroy()
                self.canvas.gl_static_overlay_renderer.destroy()
                self.canvas.gl_video_renderer.release()
                self.canvas.doneCurrent()
            except Exception:
                pass
        if hasattr(self, "idle_layer_cache"):
            self.idle_layer_cache.shutdown()
        if hasattr(self, "recovery_store"):
            self.recovery_store.complete_clean_shutdown()
        self.settings.sync()
        event.accept()
