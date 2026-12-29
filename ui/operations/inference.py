from __future__ import annotations
from app.i18n import tr
from app.constants import PERFORMANCE_DEFAULTS
from ui.file_picker import get_open_file_name
from ui.help_text import help_message, set_help
from PySide6.QtCore import QProcess
from PySide6.QtCore import QProcessEnvironment
from PySide6.QtCore import QTimer
from PySide6.QtCore import Qt
from ui.widgets import QCheckBox
from PySide6.QtWidgets import QFileDialog, QMenu
from PySide6.QtWidgets import QGridLayout
from ui.widgets import QLabel
from PySide6.QtWidgets import QMessageBox
from PySide6.QtWidgets import QProgressBar
from ui.widgets import QPushButton
from PySide6.QtWidgets import QSpinBox
from ui.widgets import QTabWidget
from PySide6.QtWidgets import QVBoxLayout
from PySide6.QtWidgets import QWidget
from ui.inference_controller import InferenceUIController, temporary_worker_file
from ui.inference_controller import configure_status_area
from ui.inference_controller import input_label
from ui.inference_controller import mode_combo
from ui.inference_controller import protect_inputs
from pathlib import Path
from core.reviewer_core import safe_float
from core.reviewer_core import safe_int
from typing import Any
import json
import math
import shutil
import subprocess
import sys
import time
from app.config import DEFAULT_MODEL_CONFIG, DEFAULT_MODEL_PATH, INFERENCE_RESULTS_DIR, PROJECT_DIR, config_path_value, resolve_config_path
from media.decoding import hidden_subprocess_kwargs
from app.paths import bundled_binary_root, bundled_candidate, is_packaged
from ui.inference_dialogs import BatchInferenceDialog, CompactDoubleSpinBox, InferenceSettingsDialog, InferenceSizeSpinBox, ModelTrainingInfoDialog
from ui.widgets import QComboBox, ResolvedComboBox, QLineEdit, SimpleFloatEdit, SimpleIntEdit


class OperationsInferenceMixin:
    def toggle_performance_monitor(self, checked):
        monitor = getattr(self, 'performance_monitor', None)
        if checked:
            if monitor is None:
                from ui.performance_monitor import PerformanceMonitor
                monitor = self.performance_monitor = PerformanceMonitor(self,
                    device_provider=lambda: self.inference_device_combo.currentText())
                monitor.closed.connect(lambda: self.inference_monitor_btn.setChecked(False))
            monitor.show()
        elif monitor is not None:
            monitor.close()

    def _build_inference_panel(self) -> QWidget:
        panel = QWidget()
        outer = QVBoxLayout(panel)
        outer.setContentsMargins(0, 0, 0, 0)
        self.inference_tabs = QTabWidget()
        outer.addWidget(self.inference_tabs)
        controls, inference = QWidget(), QWidget()
        self.inference_tabs.addTab(controls, tr("Control"))
        self.inference_tabs.addTab(inference, tr("Model"))
        self.inference_monitor_btn = QPushButton(tr("Monitor"))
        self.inference_monitor_btn.setCheckable(True)
        set_help(self.inference_monitor_btn, help_message('monitor.open'))
        self.inference_monitor_btn.toggled.connect(self.toggle_performance_monitor)
        self.inference_tabs.setCornerWidget(self.inference_monitor_btn, Qt.Corner.TopRightCorner)
        dl = QGridLayout(controls)
        il = QGridLayout(inference)
        il.setContentsMargins(4, 1, 2, 0)
        dl.setContentsMargins(4, 1, 2, 0)
        dl.setHorizontalSpacing(5)
        dl.setVerticalSpacing(3)
        self.inference_model_edit = QLineEdit(self.display_file_path(resolve_config_path(self.settings.value("inference/model_path", DEFAULT_MODEL_CONFIG), DEFAULT_MODEL_PATH)))
        self.inference_model_browse_btn = QPushButton(tr("Browse"))
        menu = QMenu(self.inference_model_browse_btn)
        menu.addAction(tr('Choose inference model'), self.choose_inference_model_file)
        menu.addAction(tr('SLEAP model folder'), lambda: self.choose_sleap_sources(True))
        menu.addAction(tr('SLEAP checkpoints'), lambda: self.choose_sleap_sources(False))
        self.inference_model_browse_btn.setMenu(menu)
        self.inference_output_edit = QLineEdit(self.display_file_path(self.inference_output_dir))
        self.inference_device_combo = ResolvedComboBox()
        self.inference_device_combo.setResolution('auto', 'pending')
        inference_devices = ["auto", "cpu"]
        if sys.platform == "darwin":
            inference_devices.insert(1, "mps")
        else:
            inference_devices.insert(1, "cuda")
        self.inference_device_combo.addItems(inference_devices)
        device = str(self.settings.value("inference/device", "auto")).strip().lower()
        self.inference_device_combo.setCurrentText(device if device in inference_devices else "auto")
        self.inference_pipeline_combo = QComboBox()
        self.inference_pipeline_combo.addItems(["track_batch", "predict_integrator", "process_integrator"])
        pipeline = str(self.settings.value("inference/pipeline", "track_batch"))
        if pipeline in {"track_batch", "predict_integrator", "process_integrator"}:
            self.inference_pipeline_combo.setCurrentText(pipeline)
        self.inference_half_check = QCheckBox(tr("half"))
        self.inference_half_check.setChecked(str(self.settings.value("inference/half", "0")).lower() not in {"0", "false", "no"})
        self.inference_show_frame_check = QCheckBox(tr("Follow progress"))
        self.inference_show_frame_check.setChecked(str(self.settings.value("inference/show_frame", "0")).lower() not in {"0", "false", "no"})
        self.inference_batch_size_spin = SimpleIntEdit()
        self.inference_batch_size_spin.setRange(1, 65536)
        self.inference_batch_size_spin.setValue(max(1, safe_int(self.settings.value("inference/yolo_batch_size", PERFORMANCE_DEFAULTS["inference/yolo_batch_size"]), PERFORMANCE_DEFAULTS["inference/yolo_batch_size"]) or PERFORMANCE_DEFAULTS["inference/yolo_batch_size"]))
        set_help(self.inference_batch_size_spin, help_message('operations.inference.inference_batch_size_spin'))
        self.inference_batch_wait_spin = SimpleFloatEdit()
        self.inference_batch_wait_spin.setRange(0.0, 10.0)
        self.inference_batch_wait_spin.setDecimals(2)
        self.inference_batch_wait_spin.setSingleStep(0.05)
        self.inference_batch_wait_spin.setValue(max(0.0, safe_float(self.settings.value("inference/batch_wait_s", "0.35"), 0.35)))
        set_help(self.inference_batch_wait_spin, help_message('operations.inference.inference_batch_wait_spin'))
        self.inference_predict_workers_spin = SimpleIntEdit()
        self.inference_predict_workers_spin.setRange(1, 64)
        self.inference_predict_workers_spin.setValue(max(1, safe_int(self.settings.value("inference/predict_workers", PERFORMANCE_DEFAULTS["inference/predict_workers"]), PERFORMANCE_DEFAULTS["inference/predict_workers"]) or PERFORMANCE_DEFAULTS["inference/predict_workers"]))
        set_help(self.inference_predict_workers_spin, help_message('operations.inference.inference_predict_workers_spin'))
        self.inference_batch_btn = QPushButton(tr("Batch"))
        self.inference_start_btn = QPushButton(tr("Start"))
        self.inference_pause_btn = QPushButton(tr("Pause"))
        self.inference_stop_btn = QPushButton(tr("Stop"))
        self.inference_pause_btn.setEnabled(False)
        self.inference_stop_btn.setEnabled(False)
        self.inference_batch_btn.clicked.connect(self.open_batch_inference_dialog)
        self.inference_start_btn.clicked.connect(self.start_single_inference)
        self.inference_pause_btn.clicked.connect(self.toggle_inference_pause)
        self.inference_stop_btn.clicked.connect(self.stop_inference_process)
        self.inference_pipeline_combo.currentTextChanged.connect(self.sync_inference_pipeline_controls)
        self.inference_progress = QProgressBar()
        self.inference_progress.setRange(0, 100)
        self.inference_status_label = QLabel(tr("No inference running"))
        il.addWidget(QLabel(tr("Model:")), 0, 0)
        il.addWidget(self.inference_model_edit, 0, 1, 1, 4)
        il.addWidget(self.inference_model_browse_btn, 0, 5)
        self.inference_model_info_label = QLabel(tr("Model family: — · Training imgsz: —"))
        set_help(self.inference_model_info_label, help_message('operations.inference.inference_model_info_label'))
        self.inference_training_btn = QPushButton(tr("Model details"))
        self.inference_training_btn.setEnabled(False)
        il.addWidget(self.inference_model_info_label, 1, 0, 1, 4)
        il.addWidget(self.inference_training_btn, 1, 4, 1, 2)
        self.inference_yolo_conf = CompactDoubleSpinBox()
        self.inference_yolo_conf.setRange(0, 1)
        self.inference_yolo_conf.setDecimals(4)
        self.inference_yolo_conf.setSingleStep(.01)
        self.inference_yolo_conf.setValue(float(self.settings.value('inference/yolo_conf', .10)))
        set_help(self.inference_yolo_conf, help_message('operations.inference.inference_yolo_conf'))
        self.inference_main_conf = CompactDoubleSpinBox()
        self.inference_main_conf.setRange(0, 1)
        self.inference_main_conf.setDecimals(4)
        self.inference_main_conf.setSingleStep(.01)
        set_help(self.inference_main_conf, help_message('operations.inference.inference_main_conf'))
        self.inference_yolo_iou = CompactDoubleSpinBox()
        self.inference_yolo_iou.setRange(0, 1)
        self.inference_yolo_iou.setDecimals(4)
        self.inference_yolo_iou.setSingleStep(.01)
        self.inference_yolo_iou.setValue(float(self.settings.value('inference/yolo_iou', .45)))
        set_help(self.inference_yolo_iou, help_message('operations.inference.inference_yolo_iou'))
        self.inference_yolo_imgsz = InferenceSizeSpinBox()
        self.inference_yolo_imgsz.setValue(int(self.settings.value('inference/yolo_imgsz', 640)))
        self.inference_yolo_imgsz.snap()
        set_help(self.inference_yolo_imgsz, help_message('operations.inference.inference_yolo_imgsz'))
        self.inference_yolo_max_det = QSpinBox()
        self.inference_yolo_max_det.setRange(1, 100000)
        self.inference_yolo_max_det.setValue(int(self.settings.value('inference/yolo_max_det', 500)))
        set_help(self.inference_yolo_max_det, help_message('operations.inference.inference_yolo_max_det'))
        self.inference_yolo_nms = QComboBox()
        self.inference_yolo_nms.addItem("Auto (None)", "auto")
        self.inference_yolo_nms.addItem("True", "true")
        self.inference_yolo_nms.addItem("False", "false")
        self.inference_yolo_nms.setCurrentIndex(max(0, self.inference_yolo_nms.findData(str(self.settings.value('inference/yolo_nms', 'auto')))))
        set_help(self.inference_yolo_nms, help_message('operations.inference.inference_yolo_nms'))
        self.inference_yolo_augment = QCheckBox(tr("Augment"))
        self.inference_yolo_augment.setChecked(str(self.settings.value('inference/yolo_augment', 'false')).lower() in ('true', '1'))
        set_help(self.inference_yolo_augment, help_message('operations.inference.inference_yolo_augment'))
        self.inference_yolo_agnostic_nms = QCheckBox(tr("Agnostic NMS"))
        self.inference_yolo_agnostic_nms.setChecked(str(self.settings.value('inference/yolo_agnostic_nms', 'false')).lower() in ('true', '1'))
        set_help(self.inference_yolo_agnostic_nms, help_message('operations.inference.inference_yolo_agnostic_nms'))
        il.addWidget(input_label(tr("Image size:"), self.inference_yolo_imgsz), 2, 0, alignment=Qt.AlignRight)
        il.addWidget(self.inference_yolo_imgsz, 2, 1)
        self.inference_fixed_size = QLabel()
        il.addWidget(self.inference_fixed_size, 2, 1)
        il.addWidget(input_label(tr("Max det:"), self.inference_yolo_max_det), 2, 2, alignment=Qt.AlignRight)
        il.addWidget(self.inference_yolo_max_det, 2, 3)
        self.inference_keypoints_btn = QPushButton(tr('Keypoint setup…'))
        self.inference_keypoints_btn.setEnabled(False)
        self.inference_keypoints_btn.clicked.connect(lambda: self.pose_panel.open_definitions(model=True))
        il.addWidget(self.inference_keypoints_btn, 2, 4, 1, 2)
        il.addWidget(input_label(tr("Conf floor:"), self.inference_yolo_conf), 3, 0, alignment=Qt.AlignRight)
        il.addWidget(self.inference_yolo_conf, 3, 1)
        il.addWidget(input_label(tr("Conf main:"), self.inference_main_conf), 3, 2, alignment=Qt.AlignRight)
        il.addWidget(self.inference_main_conf, 3, 3)
        il.addWidget(input_label(tr("IoU:"), self.inference_yolo_iou), 3, 4, alignment=Qt.AlignRight)
        il.addWidget(self.inference_yolo_iou, 3, 5)
        il.addWidget(input_label(tr("NMS:"), self.inference_yolo_nms), 4, 0, alignment=Qt.AlignRight)
        il.addWidget(self.inference_yolo_nms, 4, 1)
        il.addWidget(self.inference_yolo_agnostic_nms, 4, 2, 1, 2, alignment=Qt.AlignCenter)
        il.addWidget(self.inference_yolo_augment, 4, 4, 1, 2, alignment=Qt.AlignCenter)
        il.setRowStretch(5, 1)
        dl.addWidget(QLabel(tr("Output:")), 1, 0)
        dl.addWidget(self.inference_output_edit, 1, 1, 1, 5)
        self.inference_output_browse_btn = browse_out = QPushButton(tr("..."))
        browse_out.clicked.connect(self.choose_inference_output_dir)
        dl.addWidget(browse_out, 1, 6)
        dl.addWidget(QLabel(tr("Device:")), 2, 0)
        dl.addWidget(self.inference_device_combo, 2, 1)
        dl.addWidget(self.inference_half_check, 2, 2, alignment=Qt.AlignRight)
        dl.addWidget(QLabel(tr("Batch:")), 2, 3, alignment=Qt.AlignRight)
        dl.addWidget(self.inference_batch_size_spin, 2, 4)
        dl.addWidget(self.inference_show_frame_check, 2, 5, 1, 2, alignment=Qt.AlignCenter)
        dl.addWidget(QLabel(tr("Pipeline:")), 3, 0)
        dl.addWidget(self.inference_pipeline_combo, 3, 1, 1, 2)
        dl.addWidget(QLabel(tr("Batch wait s:")), 3, 3, alignment=Qt.AlignRight)
        dl.addWidget(self.inference_batch_wait_spin, 3, 4)
        dl.addWidget(QLabel(tr("Workers:")), 3, 5, alignment=Qt.AlignRight)
        dl.addWidget(self.inference_predict_workers_spin, 3, 6)
        dl.setRowStretch(4, 1)
        self.inference_ui = InferenceUIController(self, InferenceSettingsDialog)
        controller = self.inference_ui
        self.inference_mode_combo = mode_combo(self, str(self.settings.value("inference/mode", "raw-postprocess")))
        self.inference_settings_btn = QPushButton(tr("Settings"))
        set_help(self.inference_settings_btn, help_message('operations.inference.inference_settings_btn'))
        self.inference_settings_btn.clicked.connect(controller.open_settings)
        controller.cache_btn = QPushButton(tr("Choose raw"))
        controller.cache_btn.setCheckable(True)
        controller.cache_btn.clicked.connect(controller.choose_cache)
        controller.load_btn = QPushButton(tr("Load"))
        controller.load_btn.setEnabled(False)
        set_help(controller.load_btn, help_message('operations.inference.controller_load_btn'))
        controller.load_btn.clicked.connect(controller.load_result)
        dl.addWidget(QLabel(tr("Mode:")), 4, 0)
        dl.addWidget(self.inference_mode_combo, 4, 1, 1, 2)
        dl.addWidget(self.inference_settings_btn, 4, 3)
        dl.addWidget(controller.cache_btn, 4, 4, 1, 2)
        dl.addWidget(self.inference_batch_btn, 4, 6)
        dl.addWidget(self.inference_start_btn, 5, 0)
        dl.addWidget(self.inference_pause_btn, 5, 1)
        dl.addWidget(self.inference_stop_btn, 5, 2)
        dl.addWidget(self.inference_progress, 5, 3, 1, 3)
        dl.addWidget(controller.load_btn, 5, 6)
        dl.addWidget(self.inference_status_label, 6, 0, 1, 7)
        configure_status_area(self, dl)
        self.inference_training_btn.clicked.connect(self.open_inference_model_details)
        self.inference_model_edit.textChanged.connect(controller.schedule_model_info)
        self.inference_yolo_nms.currentIndexChanged.connect(controller.sync_nms_ui)
        controller.bind_settings()
        controller.sync_confidence_controls()
        self.inference_yolo_conf.valueChanged.connect(controller.confidence_controls_changed)
        self.inference_main_conf.valueChanged.connect(controller.confidence_controls_changed)
        controller.schedule_model_info()
        controller.sync_nms_ui()
        protect_inputs(panel)
        controller.show_cache({})
        set_help(self.inference_model_edit, help_message('operations.inference.inference_model_edit'))
        set_help(self.inference_pipeline_combo, help_message('operations.inference.inference_pipeline_combo'))
        set_help(self.inference_show_frame_check, help_message('operations.inference.inference_show_frame_check'))
        set_help(self.inference_output_edit, help_message('operations.inference.inference_output_edit'))
        set_help(self.inference_device_combo, help_message('operations.inference.inference_device_combo'))
        set_help(self.inference_half_check, help_message('operations.inference.inference_half_check'))
        set_help(self.inference_batch_size_spin, help_message('operations.inference.inference_batch_size_spin_2'))
        set_help(self.inference_batch_wait_spin, help_message('operations.inference.inference_batch_wait_spin_2'))
        self.sync_inference_pipeline_controls()
        return panel

    def sync_inference_pipeline_controls(self, *_args) -> None:
        if not hasattr(self, "inference_pipeline_combo"):
            return
        pipeline = self.inference_pipeline_combo.currentText().strip()
        worker_enabled = pipeline in {"predict_integrator", "process_integrator"}
        self.inference_predict_workers_spin.setEnabled(worker_enabled)
        if pipeline == "track_batch":
            set_help(self.inference_predict_workers_spin, help_message('operations.inference.inference_predict_workers_spin_2'))
        elif pipeline == "predict_integrator":
            set_help(self.inference_predict_workers_spin, help_message('operations.inference.inference_predict_workers_spin_3'))
        else:
            set_help(self.inference_predict_workers_spin, help_message('operations.inference.inference_predict_workers_spin_4'))

    def open_inference_model_details(self):
        info = self.inference_ui.model_info
        if not info:
            return
        path = resolve_config_path(self.inference_model_edit.text(), DEFAULT_MODEL_PATH)
        dialog = self.inference_details = ModelTrainingInfoDialog(info, self, path)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        dialog.open()

    def choose_sleap_sources(self, folder):
        start = str(resolve_config_path(self.inference_model_edit.text(), DEFAULT_MODEL_PATH).parent)
        if folder:
            path = QFileDialog.getExistingDirectory(self, tr('SLEAP model folder'), start)
            paths = [path] if path else []
        else:
            from inference.sleap_bridge import checkpoint_paths
            paths, _ = QFileDialog.getOpenFileNames(
                self, tr('SLEAP checkpoints'), start, 'SLEAP (*.ckpt)',
                options=QFileDialog.Option.DontUseNativeDialog | QFileDialog.Option.DontUseCustomDirectoryIcons)
            if len(paths) == 1:
                pair = checkpoint_paths(paths[0])
                if len(pair) == 2:
                    paths = list(map(str, pair))
                else:
                    other, _ = get_open_file_name(self, tr('Select second checkpoint'),
                                                   str(pair[0].parent.parent), 'SLEAP (*.ckpt)')
                    paths = paths + [other] if other else []
        if paths:
            self.pack_selected_sleap(paths)

    def pack_selected_sleap(self, paths):
        from ui.inference_dialogs import pack_sleap_selection
        def report(message):
            if message == tr('Packing model…'):
                self.statusBar().showMessage(message)
            else:
                self.statusBar().clearMessage()
                QMessageBox.warning(self, tr('SLEAP checkpoints'), message)
        if len(paths) > 2:
            QMessageBox.warning(self, tr('SLEAP checkpoints'), tr('Select at most two checkpoints.'))
            return
        pack_sleap_selection(self, self, self.inference_model_browse_btn, report, Path(paths[0]),
                             paths[1] if len(paths) == 2 else None, self.select_inference_model)

    def choose_inference_model_file(self) -> None:
        current = resolve_config_path(self.inference_model_edit.text().strip() or self.settings.value("inference/model_path", DEFAULT_MODEL_CONFIG), DEFAULT_MODEL_PATH)
        start_dir = str(current if current.is_file() else current.parent if current.parent.exists() else resolve_config_path(self.settings.value("paths/last_model_dir", "models"), DEFAULT_MODEL_PATH.parent))
        path, _ = get_open_file_name(
            self,
            tr("Choose inference model"),
            start_dir,
            "Model files (*.pt *.arpose *.ckpt *.pth *.onnx *.torchscript *.engine training_config.yaml);;SLEAP (*.arpose *.ckpt training_config.yaml);;Torchvision (*.pth);;Ultralytics (*.pt *.onnx *.torchscript *.engine);;All files (*.*)",
        )
        if path and Path(path).name == 'training_config.yaml':
            self.pack_selected_sleap([path])
        elif path:
            self.select_inference_model(path)

    def select_inference_model(self, path):
        self.statusBar().clearMessage()
        if path:
            self.inference_model_edit.setText(self.display_file_path(path))
            self.settings.setValue("inference/model_path", config_path_value(path))
            self.remember_dir("paths/last_model_dir", path)
            self.settings.sync()

    def choose_inference_output_dir(self) -> None:
        path = QFileDialog.getExistingDirectory(self, tr("Choose inference output folder"), str(resolve_config_path(self.inference_output_edit.text(), INFERENCE_RESULTS_DIR)))
        if path:
            self.inference_output_edit.setText(self.display_file_path(path))
            self.inference_output_dir = Path(path)
            self.settings.setValue("inference/output_dir", config_path_value(path))
            self.remember_dir("paths/last_save_dir", path)

    def inference_worker_command(self) -> tuple[str, list[str]]:
        from app.inference_launch import worker_command
        return worker_command(self.settings, PROJECT_DIR, packaged=is_packaged())

    def probe_inference_worker_device(self, requested: str, timeout_s: float = 30.0) -> tuple[bool, str, str]:
        try:
            program, prefix = self.inference_worker_command()
            result = subprocess.run(
                [program, *prefix, "--probe-device", "--device", str(requested)],
                capture_output=True,
                text=True,
                timeout=max(2.0, float(timeout_s)),
                **hidden_subprocess_kwargs(),
            )
        except subprocess.TimeoutExpired:
            return False, "", f"InferenceWorker device probe timed out after {timeout_s:g}s"
        except Exception as exc:
            return False, "", f"InferenceWorker device probe failed to start: {exc}"
        lines = [line.strip() for line in (result.stdout or "").splitlines() if line.strip().startswith("{")]
        try:
            payload = json.loads(lines[-1]) if lines else {}
        except Exception:
            payload = {}
        if result.returncode == 0 and payload.get("ok"):
            return True, str(payload.get("device", requested)), str(payload.get("device_name", ""))
        detail = str(payload.get("error") or (result.stderr or "").strip() or (result.stdout or "").strip() or f"exit code {result.returncode}")
        return False, "", detail[:500]

    def resolve_inference_device_for_launch(self) -> str | None:
        requested = self.inference_device_combo.currentText().strip().lower() if hasattr(self, "inference_device_combo") else "auto"
        ok, resolved, detail = self.probe_inference_worker_device(requested)
        if ok:
            if requested == 'auto':
                self.inference_device_combo.setResolution('auto', resolved or 'pending')
            return resolved or requested
        if requested == "auto":
            # A correctly built worker resolves auto to CPU when no accelerator is available.
            QMessageBox.critical(self, tr("Inference worker unavailable"), tr(detail))
            return None
        answer = QMessageBox.question(
            self,
            tr("Requested inference device unavailable"),
            tr('InferenceWorker cannot use {v0}:\n{v1}\n\nFall back to CPU for this run?', v0=(requested), v1=(detail)),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return None
        ok, resolved, cpu_detail = self.probe_inference_worker_device("cpu")
        if not ok:
            QMessageBox.critical(self, tr("CPU worker unavailable"), tr(cpu_detail))
            return None
        if hasattr(self, "inference_device_combo"):
            self.inference_device_combo.setCurrentText("cpu")
        self.settings.setValue("inference/device", "cpu")
        return resolved or "cpu"

    def start_single_inference(self) -> None:
        if self.inference_mode_combo.currentData() == "replay":
            self.inference_ui.start_replay()
            return
        if self.session.video_path is None:
            QMessageBox.information(self, tr("No video"), tr("Open a video before starting inference."))
            return
        output_dir = resolve_config_path(self.inference_output_edit.text(), INFERENCE_RESULTS_DIR)
        self.start_inference_process(Path(self.session.video_path), output_dir)

    def start_inference_process(self, video_path: Path, output_dir: Path, *, batch_dialog: BatchInferenceDialog | None = None) -> QProcess | None:
        if batch_dialog is None and self.inference_process is not None and (self.inference_process.property("launch_pending") or self.inference_process.state() != QProcess.ProcessState.NotRunning):
            QMessageBox.information(self, tr("Inference running"), tr("Stop the current inference process first."))
            return self.inference_process
        prepared = self.inference_ui.prepare_launch(video_path, output_dir, batch_dialog)
        if prepared is None:
            return None
        video_path, output_dir, mode_args, mode = prepared
        output_dir.mkdir(parents=True, exist_ok=True)
        if "--run-name" in mode_args:
            self.settings.setValue("inference/output_dir", config_path_value(output_dir.parent))
        if hasattr(self, "inference_model_edit"):
            self.settings.setValue("inference/model_path", config_path_value(self.inference_model_edit.text().strip()))
        launch_device = "cpu" if mode == "replay" else self.resolve_inference_device_for_launch()
        if launch_device is None:
            Path(mode_args[mode_args.index('--postprocess-config') + 1]).unlink(missing_ok=True)
            return None
        if mode != "replay" and hasattr(self, "inference_device_combo"):
            self.settings.setValue("inference/device", self.inference_device_combo.currentText())
        if hasattr(self, "inference_pipeline_combo"):
            self.settings.setValue("inference/pipeline", self.inference_pipeline_combo.currentText())
        if hasattr(self, "inference_half_check"):
            self.settings.setValue("inference/half", int(self.inference_half_check.isChecked()))
        if hasattr(self, "inference_show_frame_check"):
            self.settings.setValue("inference/show_frame", int(self.inference_show_frame_check.isChecked()))
        if hasattr(self, "inference_batch_size_spin"):
            self.settings.setValue("inference/yolo_batch_size", int(self.inference_batch_size_spin.value()))
        if hasattr(self, "inference_batch_wait_spin"):
            self.settings.setValue("inference/batch_wait_s", f"{float(self.inference_batch_wait_spin.value()):.2f}")
        if hasattr(self, "inference_predict_workers_spin"):
            self.settings.setValue("inference/predict_workers", int(self.inference_predict_workers_spin.value()))
        self.settings.sync()
        control = temporary_worker_file('run', '.ctl')
        proc = QProcess(self)
        proc.setProperty("inference_job", True)
        proc.setProperty("inference_mode", mode)
        proc.setProperty("video_path", str(video_path))
        proc.setProperty("auto_load_empty", bool(batch_dialog is None
            and self.inference_ui.session_is_empty() and self.session.video_path is not None
            and Path(self.session.video_path).resolve() == video_path.resolve()))
        proc.setProperty("launch_pending", True)
        try:
            worker_program, worker_prefix_args = self.inference_worker_command()
        except Exception as exc:
            proc.setProperty("launch_pending", False)
            proc.deleteLater()
            QMessageBox.critical(self, tr("Inference worker unavailable"), tr(str(exc)))
            return None
        proc.setProgram(worker_program)
        proc.setProperty("worker_backend", "source" if worker_prefix_args else "compiled")
        self.apply_gpu_runtime_settings()
        process_env = QProcessEnvironment.systemEnvironment()
        process_env.insert("ANNOTATION_REVIEWER_ALLOW_TF32", "1" if getattr(self, "gpu_tf32_check", None) is not None and self.gpu_tf32_check.isChecked() else "0")
        proc.setProcessEnvironment(process_env)
        args = [
            *worker_prefix_args,
            *mode_args,
            "--video",
            str(video_path),
            "--output-dir",
            str(output_dir),
            "--model",
            str(resolve_config_path(self.inference_model_edit.text(), DEFAULT_MODEL_PATH)) if hasattr(self, "inference_model_edit") else str(DEFAULT_MODEL_PATH),
            "--device",
            launch_device,
            "--control-file",
            str(control),
            "--progress-interval",
            str(self.settings.value("inference/progress_interval", "0.25")),
            "--partial-interval",
            str(self.settings.value("inference/partial_interval", "2.0")),
            "--yolo-batch-size",
            str(self.settings.value("inference/yolo_batch_size", PERFORMANCE_DEFAULTS["inference/yolo_batch_size"])),
            "--batch-wait",
            str(self.settings.value("inference/batch_wait_s", "0.10")),
            "--predict-workers",
            str(self.settings.value("inference/predict_workers", PERFORMANCE_DEFAULTS["inference/predict_workers"])),
            "--pipeline",
            str(self.settings.value("inference/pipeline", "track_batch")),
            "--yolo-conf", str(self.inference_yolo_conf.value()),
            "--yolo-iou", str(self.inference_yolo_iou.value()),
            "--yolo-imgsz", str(self.inference_yolo_imgsz.value()),
            "--yolo-max-det", str(self.inference_yolo_max_det.value()),
            "--class-names", json.dumps(self.model_class_names,ensure_ascii=True,separators=(',',':')),
            "--yolo-nms", str(self.inference_yolo_nms.currentData()),
            *(['--yolo-augment'] if self.inference_yolo_augment.isChecked() else []),
            *(['--yolo-agnostic-nms'] if self.inference_yolo_agnostic_nms.isChecked() else []),
            "--decode-backend",
            str(self.settings.value("inference/decode_backend", "ffmpeg")),
            "--ffmpeg-path",
            str(self.settings.value("decoder/ffmpeg_path", "ffmpeg")),
            "--ffprobe-path",
            str(self.settings.value("decoder/ffprobe_path", "ffprobe")),
            "--ffmpeg-hwaccel",
            str(self.settings.value("inference/ffmpeg_hwaccel", "none")),
            "--ffmpeg-video-codec",
            str(self.settings.value("inference/ffmpeg_video_codec", "auto")),
            "--ffmpeg-threads",
            str(self.settings.value("inference/ffmpeg_threads", PERFORMANCE_DEFAULTS["inference/ffmpeg_threads"])),
            "--motion-max-dim",
            str(self.settings.value("inference/motion_max_dim", "480")),
            "--reid",
            str(self.settings.value("inference/reid", "0")),
        ]
        if batch_dialog is not None and batch_dialog.auto_parallel_check.isChecked() and batch_dialog.adaptive_batch_limit:
            batch_index = args.index("--yolo-batch-size")+1
            args[batch_index] = str(min(int(args[batch_index]), batch_dialog.adaptive_batch_limit))
        if hasattr(self, "inference_half_check") and self.inference_half_check.isChecked():
            args.append("--half")
        if hasattr(self, "inference_show_frame_check") and self.inference_show_frame_check.isChecked():
            args.append("--emit-progress-rows")
        proc.setArguments(args)
        proc.setProperty("stdout_buffer", "")
        from ui.reviewer_workflows import job_start
        def stop_job():
            if batch_dialog is None:
                self.stop_inference_process()
            elif proc in batch_dialog.active_processes:
                batch_dialog.request_stop(proc, batch_dialog.active_processes[proc])
        proc.reviewer_job = job_start(self, 'inference', stop_job, video_path)
        proc.setProperty("batch_dialog", batch_dialog)
        proc.setProperty("control_file", str(control))
        proc.setProperty("config_file", mode_args[mode_args.index('--postprocess-config') + 1])
        proc.setProperty("started_at", time.perf_counter())
        proc.readyReadStandardOutput.connect(lambda p=proc: self.handle_inference_stdout(p))
        proc.readyReadStandardError.connect(lambda p=proc: self.handle_inference_stderr(p))
        proc.finished.connect(lambda exit_code, status, p=proc: self.inference_finished(p, exit_code, status))
        proc.errorOccurred.connect(lambda error, p=proc: self.inference_ui.worker_error(p, error))
        if batch_dialog is None:
            self.inference_process = proc
            self.inference_control_file = control
            self.latest_partial_annotation_path = None
            self.temporary_inference_rows_by_frame.clear()
        if batch_dialog is None and hasattr(self, "inference_start_btn"):
            self.inference_start_btn.setEnabled(False)
            self.inference_pause_btn.setEnabled(True)
            self.inference_stop_btn.setEnabled(True)
            self.inference_status_label.setText(tr('Starting inference ({v0}): {v1}', v0=(proc.property('worker_backend')), v1=(video_path.name)))
            self.inference_progress.setValue(0)
        def launch_after_roi_release():
            proc.setProperty("launch_pending", False)
            if self.tracking_controller.closed or control.read_text(encoding="utf-8").strip() == "stop":
                self.inference_finished(proc, -1, QProcess.ExitStatus.NormalExit)
                return
            proc.start()

        self.tracking_controller.yolo.stop_then(launch_after_roi_release)
        return proc

    def handle_inference_stdout(self, proc: QProcess) -> None:
        text = str(proc.property("stdout_buffer") or "") + bytes(proc.readAllStandardOutput()).decode("utf-8", errors="replace")
        lines = text.splitlines()
        if text and not text.endswith(("\n", "\r")):
            proc.setProperty("stdout_buffer", lines.pop() if lines else text)
        else:
            proc.setProperty("stdout_buffer", "")
        for line in lines:
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                payload = json.loads(line)
            except Exception:
                continue
            if payload.get("event") == "done":
                proc.setProperty("worker_done", True)
            batch_dialog = proc.property("batch_dialog")
            if batch_dialog is not None:
                batch_dialog.handle_worker_event(payload, proc)
            self.handle_inference_event(payload, batch=bool(batch_dialog is not None), proc=proc)

    def handle_inference_stderr(self, proc: QProcess) -> None:
        text = bytes(proc.readAllStandardError()).decode("utf-8", errors="replace").strip()
        if text and hasattr(self, "inference_status_label"):
            self.inference_ui.set_status(text[-220:])

    def handle_inference_event(self, payload: dict[str, Any], *, batch: bool = False, proc: QProcess | None = None) -> None:
        if self.inference_ui.handle_event(payload, batch=batch, proc=proc):
            return
        event = str(payload.get("event", ""))
        if event == "started":
            if hasattr(self, "inference_status_label"):
                self.inference_status_label.setText(tr('Inference started on {v0} ({v1})', v0=(payload.get('device')), v1=(Path(str(payload.get('video', ''))).name)))
        elif event == "fallback":
            if hasattr(self, "inference_status_label"):
                self.inference_status_label.setText(tr('GPU failed, fallback to CPU: {v0}', v0=(payload.get('error', ''))))
        elif event == "progress":
            frame = safe_int(payload.get("frame"), 0) or 0
            total = safe_int(payload.get("total"), 1) or 1
            if getattr(proc, 'reviewer_job', None):
                proc.reviewer_job.update(frame=frame, total=total)
            if (proc is not None and proc.property("video_path") and self.session.video_path is not None
                    and Path(proc.property("video_path")).resolve() != Path(self.session.video_path).resolve()):
                return
            rows = payload.get("rows", []) or []
            self.temporary_inference_rows_by_frame[int(frame)] = [dict(row, _review_uid=f"detect:{frame}:{i}") for i, row in enumerate(rows) if isinstance(row, dict)]
            if hasattr(self, "inference_progress"):
                self.inference_progress.setValue(max(0, min(100, int(frame * 100 / max(1, total)))))
                rate_text = f" ({float(payload['rate']):.2f}x)" if payload.get("rate") is not None else ""
                self.inference_ui.set_status(tr('Inference {v0} ({v1}): frame {v2}/{v3}{v4}', v0=(payload.get('device')), v1=(proc.property('worker_backend') if proc else 'worker'), v2=(frame), v3=(total), v4=(rate_text)))
            show_inference_frame = hasattr(self, "inference_show_frame_check") and self.inference_show_frame_check.isChecked()
            same_video = (self.session.video_path is not None and
                          (proc is None or not proc.property("video_path") or
                           Path(self.session.video_path).resolve() == Path(proc.property("video_path")).resolve()))
            if same_video and not batch and show_inference_frame:
                self.sync_video_to_frame(int(frame), update_panels=False, browse=False)
            elif self.session.video_path is not None and not batch and not self.timer.isActive() and int(frame) == int(self.current_frame):
                self.show_frame(int(self.current_frame), update_panels=False)
        elif event == "partial":
            csv_text = str(payload.get("csv", "")).strip()
            reason = str(payload.get("reason", "running"))
            if csv_text:
                self.latest_partial_annotation_path = Path(csv_text)
            if hasattr(self, "inference_status_label"):
                self.inference_status_label.setText(tr('Inference partial {v0}: frame {v1}, rows {v2}', v0=(reason), v1=(payload.get('frame', '')), v2=(payload.get('rows', ''))))
            current_csv = Path(self.session.annotation_path) if self.session.annotation_path is not None else None
            if not batch and reason in {"paused", "stopped"} and self.latest_partial_annotation_path and self.latest_partial_annotation_path.exists() and current_csv != self.latest_partial_annotation_path:
                self.load_inferred_annotations(self.latest_partial_annotation_path)
        elif event == "paused":
            csv_text = str(payload.get("csv", "")).strip()
            if csv_text:
                self.latest_partial_annotation_path = Path(csv_text)
                current_csv = Path(self.session.annotation_path) if self.session.annotation_path is not None else None
                if not batch and self.latest_partial_annotation_path.exists() and current_csv != self.latest_partial_annotation_path:
                    self.load_inferred_annotations(self.latest_partial_annotation_path)
            if hasattr(self, "inference_status_label"):
                self.inference_status_label.setText(tr('Inference paused at frame {v0}', v0=(payload.get('frame', ''))))
        elif event == "done":
            rows_done = safe_int(payload.get("rows"), 0) or 0
            if rows_done <= 0:
                if hasattr(self, "inference_status_label"):
                    self.inference_status_label.setText(
                        tr("Inference finished with 0 rows. Check Decoder HW/Codec; use codec=auto for H264/HEVC mixed videos.")
                    )
                    self.inference_progress.setValue(0)
                return
            if hasattr(self, "inference_status_label"):
                started = safe_float(proc.property("started_at") if proc is not None else None, math.nan)
                elapsed = time.perf_counter() - started if math.isfinite(started) else math.nan
                elapsed_text = f"{elapsed / 60.0:.1f} min" if math.isfinite(elapsed) and elapsed >= 90 else (f"{elapsed:.1f} s" if math.isfinite(elapsed) else "?")
                self.inference_status_label.setText(tr('Inference finished in {v0}: {v1} ({v2} rows)', v0=(elapsed_text), v1=(payload.get('csv', '')), v2=(rows_done)))
                self.inference_progress.setValue(100)
            if not batch and payload.get("csv"):
                self.load_inferred_annotations(Path(str(payload.get("csv"))))
        elif event in {"error", "stopped"}:
            if hasattr(self, "inference_status_label"):
                self.inference_status_label.setText(tr('{v0}: {v1}', v0=(event), v1=(payload.get('error', ''))))
            csv_text = str(payload.get("csv", "")).strip()
            if csv_text:
                self.latest_partial_annotation_path = Path(csv_text)
            current_csv = Path(self.session.annotation_path) if self.session.annotation_path is not None else None
            if not batch and self.latest_partial_annotation_path and self.latest_partial_annotation_path.exists() and current_csv != self.latest_partial_annotation_path:
                self.load_inferred_annotations(self.latest_partial_annotation_path)

    def inference_finished(self, proc: QProcess, _exit_code: int, _status) -> None:
        from ui.reviewer_workflows import inference_job_end
        inference_job_end(self, proc, _exit_code)
        batch_dialog = proc.property("batch_dialog")
        if self.inference_process is proc:
            self.inference_process = None
        if batch_dialog is None and hasattr(self, "inference_start_btn"):
            self.inference_start_btn.setEnabled(True)
            self.inference_pause_btn.setEnabled(False)
            self.inference_stop_btn.setEnabled(False)
            self.inference_pause_btn.setText(tr("Pause"))
        try:
            for key in ('control_file', 'config_file'):
                value = proc.property(key)
                if value: Path(str(value)).unlink(missing_ok=True)
        except Exception:
            pass
        if batch_dialog is None:
            self.inference_control_file = None
        if batch_dialog is not None:
            QTimer.singleShot(0, lambda dlg=batch_dialog, p=proc: dlg.process_finished(p, bool(p.property("worker_done"))))

    def toggle_inference_pause(self) -> None:
        if self.inference_control_file is None:
            return
        paused = self.inference_pause_btn.text().casefold().startswith(tr("Resume").casefold())
        self.inference_control_file.write_text("run" if paused else "pause", encoding="utf-8")
        self.inference_pause_btn.setText(tr("Pause" if paused else "Resume"))

    def stop_inference_process(self) -> None:
        if self.inference_control_file is not None:
            try:
                self.inference_control_file.write_text("stop", encoding="utf-8")
            except Exception:
                pass
        if self.inference_process is not None and self.inference_process.state() != QProcess.ProcessState.NotRunning:
            proc = self.inference_process
            if hasattr(self, "inference_status_label"):
                self.inference_status_label.setText(tr("Stopping inference and saving partial annotations..."))

            def terminate_if_running(p=proc):
                if p.state() != QProcess.ProcessState.NotRunning:
                    if hasattr(self, "inference_status_label"):
                        self.inference_status_label.setText(tr("Inference did not stop cleanly; terminating worker..."))
                    try:
                        p.terminate()
                    except Exception:
                        pass

            def kill_if_running(p=proc):
                if p.state() != QProcess.ProcessState.NotRunning:
                    if hasattr(self, "inference_status_label"):
                        self.inference_status_label.setText(tr("Inference worker is stuck; force killing it."))
                    try:
                        p.kill()
                    except Exception:
                        pass

            QTimer.singleShot(1500, terminate_if_running)
            QTimer.singleShot(
                4500,
                kill_if_running,
            )

    def open_batch_inference_dialog(self) -> None:
        if self.batch_dialog is None:
            self.batch_dialog = BatchInferenceDialog(self)
        self.batch_dialog.setWindowModality(Qt.WindowModality.NonModal)
        self.batch_dialog.show()
        self.batch_dialog.raise_()
