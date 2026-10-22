from __future__ import annotations
from app.constants import PERFORMANCE_DEFAULTS
from ui.file_picker import get_open_file_name
from ui.help_text import help_message, set_help
from PySide6.QtCore import QProcess
from PySide6.QtCore import QProcessEnvironment
from PySide6.QtCore import QTimer
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox
from PySide6.QtWidgets import QFileDialog
from PySide6.QtWidgets import QGridLayout
from PySide6.QtWidgets import QLabel
from PySide6.QtWidgets import QMessageBox
from PySide6.QtWidgets import QProgressBar
from PySide6.QtWidgets import QPushButton
from PySide6.QtWidgets import QSpinBox
from PySide6.QtWidgets import QTabWidget
from PySide6.QtWidgets import QVBoxLayout
from PySide6.QtWidgets import QWidget
from ui.detection_controller import DetectionUIController, temporary_worker_file
from ui.detection_controller import configure_status_area
from ui.detection_controller import input_label
from ui.detection_controller import mode_combo
from ui.detection_controller import protect_inputs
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
from app.config import DEFAULT_MODEL_CONFIG, DEFAULT_MODEL_PATH, DETECTION_RESULTS_DIR, PROJECT_DIR, config_path_value, resolve_config_path
from media.decoding import hidden_subprocess_kwargs
from app.paths import bundled_binary_root, bundled_candidate, is_packaged
from ui.detection_dialogs import BatchDetectionDialog, CompactDoubleSpinBox, DetectionSettingsDialog, InferenceSizeSpinBox, ModelTrainingInfoDialog
from ui.widgets import QComboBox, ResolvedComboBox, QLineEdit, SimpleFloatEdit, SimpleIntEdit


class OperationsDetectionMixin:
    def toggle_performance_monitor(self, checked):
        monitor = getattr(self, 'performance_monitor', None)
        if checked:
            if monitor is None:
                from ui.performance_monitor import PerformanceMonitor
                monitor = self.performance_monitor = PerformanceMonitor(self,
                    device_provider=lambda: self.detect_device_combo.currentText())
                monitor.closed.connect(lambda: self.detect_monitor_btn.setChecked(False))
            monitor.show()
        elif monitor is not None:
            monitor.close()

    def _build_detection_panel(self) -> QWidget:
        panel = QWidget()
        outer = QVBoxLayout(panel)
        outer.setContentsMargins(0, 0, 0, 0)
        self.detect_tabs = QTabWidget()
        outer.addWidget(self.detect_tabs)
        controls, inference = QWidget(), QWidget()
        self.detect_tabs.addTab(controls, "Control")
        self.detect_tabs.addTab(inference, "Inference")
        self.detect_monitor_btn = QPushButton("Monitor")
        self.detect_monitor_btn.setCheckable(True)
        set_help(self.detect_monitor_btn, help_message('monitor.open'))
        self.detect_monitor_btn.toggled.connect(self.toggle_performance_monitor)
        self.detect_tabs.setCornerWidget(self.detect_monitor_btn, Qt.Corner.TopRightCorner)
        dl = QGridLayout(controls)
        il = QGridLayout(inference)
        il.setContentsMargins(4, 1, 2, 0)
        dl.setContentsMargins(4, 1, 2, 0)
        dl.setHorizontalSpacing(5)
        dl.setVerticalSpacing(3)
        self.detect_model_edit = QLineEdit(str(resolve_config_path(self.settings.value("detection/model_path", DEFAULT_MODEL_CONFIG), DEFAULT_MODEL_PATH)))
        self.detect_model_browse_btn = QPushButton("Browse")
        self.detect_model_browse_btn.clicked.connect(self.choose_detection_model_file)
        self.detect_output_edit = QLineEdit(str(self.detection_output_dir))
        self.detect_device_combo = ResolvedComboBox()
        self.detect_device_combo.setResolution('auto', 'pending')
        detection_devices = ["auto", "cpu"]
        if sys.platform == "darwin":
            detection_devices.insert(1, "mps")
        else:
            detection_devices.insert(1, "cuda")
        self.detect_device_combo.addItems(detection_devices)
        device = str(self.settings.value("detection/device", "auto")).strip().lower()
        self.detect_device_combo.setCurrentText(device if device in detection_devices else "auto")
        self.detect_pipeline_combo = QComboBox()
        self.detect_pipeline_combo.addItems(["track_batch", "predict_integrator", "process_integrator"])
        pipeline = str(self.settings.value("detection/pipeline", "track_batch"))
        if pipeline in {"track_batch", "predict_integrator", "process_integrator"}:
            self.detect_pipeline_combo.setCurrentText(pipeline)
        self.detect_half_check = QCheckBox("half")
        self.detect_half_check.setChecked(str(self.settings.value("detection/half", "0")).lower() not in {"0", "false", "no"})
        self.detect_show_frame_check = QCheckBox("Follow progress")
        self.detect_show_frame_check.setChecked(str(self.settings.value("detection/show_frame", "0")).lower() not in {"0", "false", "no"})
        self.detect_batch_size_spin = SimpleIntEdit()
        self.detect_batch_size_spin.setRange(1, 65536)
        self.detect_batch_size_spin.setValue(max(1, safe_int(self.settings.value("detection/yolo_batch_size", PERFORMANCE_DEFAULTS["detection/yolo_batch_size"]), PERFORMANCE_DEFAULTS["detection/yolo_batch_size"]) or PERFORMANCE_DEFAULTS["detection/yolo_batch_size"]))
        set_help(self.detect_batch_size_spin, help_message('operations.detection.detect_batch_size_spin'))
        self.detect_batch_wait_spin = SimpleFloatEdit()
        self.detect_batch_wait_spin.setRange(0.0, 10.0)
        self.detect_batch_wait_spin.setDecimals(2)
        self.detect_batch_wait_spin.setSingleStep(0.05)
        self.detect_batch_wait_spin.setValue(max(0.0, safe_float(self.settings.value("detection/batch_wait_s", "0.35"), 0.35)))
        set_help(self.detect_batch_wait_spin, help_message('operations.detection.detect_batch_wait_spin'))
        self.detect_predict_workers_spin = SimpleIntEdit()
        self.detect_predict_workers_spin.setRange(1, 64)
        self.detect_predict_workers_spin.setValue(max(1, safe_int(self.settings.value("detection/predict_workers", PERFORMANCE_DEFAULTS["detection/predict_workers"]), PERFORMANCE_DEFAULTS["detection/predict_workers"]) or PERFORMANCE_DEFAULTS["detection/predict_workers"]))
        set_help(self.detect_predict_workers_spin, help_message('operations.detection.detect_predict_workers_spin'))
        self.detect_batch_btn = QPushButton("Batch")
        self.detect_start_btn = QPushButton("Start")
        self.detect_pause_btn = QPushButton("Pause")
        self.detect_stop_btn = QPushButton("Stop")
        self.detect_pause_btn.setEnabled(False)
        self.detect_stop_btn.setEnabled(False)
        self.detect_batch_btn.clicked.connect(self.open_batch_detection_dialog)
        self.detect_start_btn.clicked.connect(self.start_single_detection)
        self.detect_pause_btn.clicked.connect(self.toggle_detection_pause)
        self.detect_stop_btn.clicked.connect(self.stop_detection_process)
        self.detect_pipeline_combo.currentTextChanged.connect(self.sync_detection_pipeline_controls)
        self.detect_progress = QProgressBar()
        self.detect_progress.setRange(0, 100)
        self.detect_status_label = QLabel("No detection running")
        il.addWidget(QLabel("Model:"), 0, 0)
        il.addWidget(self.detect_model_edit, 0, 1, 1, 4)
        il.addWidget(self.detect_model_browse_btn, 0, 5)
        self.detect_model_info_label = QLabel("Model family: — · Training imgsz: —")
        set_help(self.detect_model_info_label, help_message('operations.detection.detect_model_info_label'))
        self.detect_training_btn = QPushButton("Training info")
        self.detect_training_btn.setEnabled(False)
        il.addWidget(self.detect_model_info_label, 1, 0, 1, 3)
        il.addWidget(self.detect_training_btn, 1, 4, 1, 2)
        self.detect_yolo_conf = CompactDoubleSpinBox()
        self.detect_yolo_conf.setRange(0, 1)
        self.detect_yolo_conf.setDecimals(4)
        self.detect_yolo_conf.setSingleStep(.01)
        self.detect_yolo_conf.setValue(float(self.settings.value('detection/yolo_conf', .10)))
        set_help(self.detect_yolo_conf, help_message('operations.detection.detect_yolo_conf'))
        self.detect_main_conf = CompactDoubleSpinBox()
        self.detect_main_conf.setRange(0, 1)
        self.detect_main_conf.setDecimals(4)
        self.detect_main_conf.setSingleStep(.01)
        set_help(self.detect_main_conf, help_message('operations.detection.detect_main_conf'))
        self.detect_yolo_iou = CompactDoubleSpinBox()
        self.detect_yolo_iou.setRange(0, 1)
        self.detect_yolo_iou.setDecimals(4)
        self.detect_yolo_iou.setSingleStep(.01)
        self.detect_yolo_iou.setValue(float(self.settings.value('detection/yolo_iou', .45)))
        set_help(self.detect_yolo_iou, help_message('operations.detection.detect_yolo_iou'))
        self.detect_yolo_imgsz = InferenceSizeSpinBox()
        self.detect_yolo_imgsz.setValue(int(self.settings.value('detection/yolo_imgsz', 640)))
        self.detect_yolo_imgsz.snap()
        set_help(self.detect_yolo_imgsz, help_message('operations.detection.detect_yolo_imgsz'))
        self.detect_yolo_max_det = QSpinBox()
        self.detect_yolo_max_det.setRange(1, 100000)
        self.detect_yolo_max_det.setValue(int(self.settings.value('detection/yolo_max_det', 500)))
        set_help(self.detect_yolo_max_det, help_message('operations.detection.detect_yolo_max_det'))
        self.detect_yolo_nms = QComboBox()
        self.detect_yolo_nms.addItem("Auto (None)", "auto")
        self.detect_yolo_nms.addItem("True", "true")
        self.detect_yolo_nms.addItem("False", "false")
        self.detect_yolo_nms.setCurrentIndex(max(0, self.detect_yolo_nms.findData(str(self.settings.value('detection/yolo_nms', 'auto')))))
        set_help(self.detect_yolo_nms, help_message('operations.detection.detect_yolo_nms'))
        self.detect_yolo_augment = QCheckBox("Augment")
        self.detect_yolo_augment.setChecked(str(self.settings.value('detection/yolo_augment', 'false')).lower() in ('true', '1'))
        set_help(self.detect_yolo_augment, help_message('operations.detection.detect_yolo_augment'))
        self.detect_yolo_agnostic_nms = QCheckBox("Agnostic NMS")
        self.detect_yolo_agnostic_nms.setChecked(str(self.settings.value('detection/yolo_agnostic_nms', 'false')).lower() in ('true', '1'))
        set_help(self.detect_yolo_agnostic_nms, help_message('operations.detection.detect_yolo_agnostic_nms'))
        il.addWidget(input_label("Image size:", self.detect_yolo_imgsz), 2, 0, alignment=Qt.AlignRight)
        il.addWidget(self.detect_yolo_imgsz, 2, 1)
        il.addWidget(input_label("Max det:", self.detect_yolo_max_det), 2, 2, alignment=Qt.AlignRight)
        il.addWidget(self.detect_yolo_max_det, 2, 3)
        il.addWidget(input_label("Conf floor:", self.detect_yolo_conf), 3, 0, alignment=Qt.AlignRight)
        il.addWidget(self.detect_yolo_conf, 3, 1)
        il.addWidget(input_label("Conf main:", self.detect_main_conf), 3, 2, alignment=Qt.AlignRight)
        il.addWidget(self.detect_main_conf, 3, 3)
        il.addWidget(input_label("IoU:", self.detect_yolo_iou), 3, 4, alignment=Qt.AlignRight)
        il.addWidget(self.detect_yolo_iou, 3, 5)
        il.addWidget(input_label("NMS:", self.detect_yolo_nms), 4, 0, alignment=Qt.AlignRight)
        il.addWidget(self.detect_yolo_nms, 4, 1)
        il.addWidget(self.detect_yolo_agnostic_nms, 4, 2, 1, 2, alignment=Qt.AlignCenter)
        il.addWidget(self.detect_yolo_augment, 4, 4, 1, 2, alignment=Qt.AlignCenter)
        il.setRowStretch(5, 1)
        dl.addWidget(QLabel("CSV export:"), 1, 0)
        dl.addWidget(self.detect_output_edit, 1, 1, 1, 5)
        browse_out = QPushButton("...")
        browse_out.clicked.connect(self.choose_detection_output_dir)
        dl.addWidget(browse_out, 1, 6)
        dl.addWidget(QLabel("Device:"), 2, 0)
        dl.addWidget(self.detect_device_combo, 2, 1)
        dl.addWidget(self.detect_half_check, 2, 2, alignment=Qt.AlignRight)
        dl.addWidget(QLabel("Batch:"), 2, 3, alignment=Qt.AlignRight)
        dl.addWidget(self.detect_batch_size_spin, 2, 4)
        dl.addWidget(self.detect_show_frame_check, 2, 5, 1, 2, alignment=Qt.AlignCenter)
        dl.addWidget(QLabel("Pipeline:"), 3, 0)
        dl.addWidget(self.detect_pipeline_combo, 3, 1, 1, 2)
        dl.addWidget(QLabel("Batch wait s:"), 3, 3, alignment=Qt.AlignRight)
        dl.addWidget(self.detect_batch_wait_spin, 3, 4)
        dl.addWidget(QLabel("Workers:"), 3, 5, alignment=Qt.AlignRight)
        dl.addWidget(self.detect_predict_workers_spin, 3, 6)
        dl.setRowStretch(4, 1)
        self.detection_ui = DetectionUIController(self, DetectionSettingsDialog)
        controller = self.detection_ui
        self.detect_mode_combo = mode_combo(self, str(self.settings.value("detection/mode", "raw-postprocess")))
        self.detect_settings_btn = QPushButton("Settings")
        set_help(self.detect_settings_btn, help_message('operations.detection.detect_settings_btn'))
        self.detect_settings_btn.clicked.connect(controller.open_settings)
        controller.cache_btn = QPushButton("Choose raw")
        controller.cache_btn.setCheckable(True)
        controller.cache_btn.clicked.connect(controller.choose_cache)
        controller.load_btn = QPushButton("Load")
        controller.load_btn.setEnabled(False)
        set_help(controller.load_btn, help_message('operations.detection.controller_load_btn'))
        controller.load_btn.clicked.connect(controller.load_result)
        dl.addWidget(QLabel("Detection:"), 4, 0)
        dl.addWidget(self.detect_mode_combo, 4, 1, 1, 2)
        dl.addWidget(self.detect_settings_btn, 4, 3)
        dl.addWidget(controller.cache_btn, 4, 4, 1, 2)
        dl.addWidget(self.detect_batch_btn, 4, 6)
        dl.addWidget(self.detect_start_btn, 5, 0)
        dl.addWidget(self.detect_pause_btn, 5, 1)
        dl.addWidget(self.detect_stop_btn, 5, 2)
        dl.addWidget(self.detect_progress, 5, 3, 1, 3)
        dl.addWidget(controller.load_btn, 5, 6)
        dl.addWidget(self.detect_status_label, 6, 0, 1, 7)
        configure_status_area(self, dl)
        self.detect_training_btn.clicked.connect(lambda: ModelTrainingInfoDialog(controller.model_info, self).exec())
        self.detect_model_edit.textChanged.connect(controller.schedule_model_info)
        self.detect_yolo_nms.currentIndexChanged.connect(controller.sync_nms_ui)
        controller.bind_settings()
        controller.sync_confidence_controls()
        self.detect_yolo_conf.valueChanged.connect(controller.confidence_controls_changed)
        self.detect_main_conf.valueChanged.connect(controller.confidence_controls_changed)
        controller.schedule_model_info()
        controller.sync_nms_ui()
        protect_inputs(panel)
        controller.show_cache({})
        set_help(self.detect_model_edit, help_message('operations.detection.detect_model_edit'))
        set_help(self.detect_pipeline_combo, help_message('operations.detection.detect_pipeline_combo'))
        set_help(self.detect_show_frame_check, help_message('operations.detection.detect_show_frame_check'))
        set_help(self.detect_output_edit, help_message('operations.detection.detect_output_edit'))
        set_help(self.detect_device_combo, help_message('operations.detection.detect_device_combo'))
        set_help(self.detect_half_check, help_message('operations.detection.detect_half_check'))
        set_help(self.detect_batch_size_spin, help_message('operations.detection.detect_batch_size_spin_2'))
        set_help(self.detect_batch_wait_spin, help_message('operations.detection.detect_batch_wait_spin_2'))
        self.sync_detection_pipeline_controls()
        return panel

    def sync_detection_pipeline_controls(self, *_args) -> None:
        if not hasattr(self, "detect_pipeline_combo"):
            return
        pipeline = self.detect_pipeline_combo.currentText().strip()
        worker_enabled = pipeline in {"predict_integrator", "process_integrator"}
        self.detect_predict_workers_spin.setEnabled(worker_enabled)
        if pipeline == "track_batch":
            set_help(self.detect_predict_workers_spin, help_message('operations.detection.detect_predict_workers_spin_2'))
        elif pipeline == "predict_integrator":
            set_help(self.detect_predict_workers_spin, help_message('operations.detection.detect_predict_workers_spin_3'))
        else:
            set_help(self.detect_predict_workers_spin, help_message('operations.detection.detect_predict_workers_spin_4'))

    def choose_detection_model_file(self) -> None:
        current = resolve_config_path(self.detect_model_edit.text().strip() or self.settings.value("detection/model_path", DEFAULT_MODEL_CONFIG), DEFAULT_MODEL_PATH)
        start_dir = str(current if current.is_file() else current.parent if current.parent.exists() else resolve_config_path(self.settings.value("paths/last_model_dir", "models"), DEFAULT_MODEL_PATH.parent))
        path, _ = get_open_file_name(
            self,
            "Choose detection model",
            start_dir,
            "Model files (*.pt *.pth *.onnx *.engine);;All files (*.*)",
        )
        if path:
            self.detect_model_edit.setText(path)
            self.settings.setValue("detection/model_path", config_path_value(path))
            self.remember_dir("paths/last_model_dir", path)
            self.settings.sync()

    def choose_detection_output_dir(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Choose detection output folder", self.detect_output_edit.text())
        if path:
            self.detect_output_edit.setText(path)
            self.detection_output_dir = Path(path)
            self.settings.setValue("detection/output_dir", config_path_value(path))
            self.remember_dir("paths/last_save_dir", path)

    def detection_worker_command(self) -> tuple[str, list[str]]:
        """Return the external compiled worker command (or source worker in development)."""
        configured = str(self.settings.value("detection/worker_path", "") or "").strip()
        configured_python = str(self.settings.value("detection/python_executable", "") or "").strip()
        candidates: list[Path] = []
        if configured:
            candidates.append(resolve_config_path(configured, PROJECT_DIR / "DetectionWorker"))
        if not is_packaged():
            candidates.append(PROJECT_DIR / "detection" / "detection_worker.py")
        executable_name = "DetectionWorker.exe" if sys.platform == "win32" else "DetectionWorker"
        candidates += [
            bundled_candidate("DetectionWorker/" + executable_name),
            bundled_binary_root() / "DetectionWorker" / executable_name,
            PROJECT_DIR / "DetectionWorker" / executable_name,
            PROJECT_DIR / executable_name,
        ]

        for worker_path in candidates:
            if not worker_path.exists():
                continue
            if worker_path.suffix.lower() == ".py":
                python_program = configured_python or sys.executable or shutil.which("python") or shutil.which("python3") or ""
                if python_program:
                    return str(python_program), [str(worker_path)]
                continue
            return str(worker_path), []
        raise RuntimeError(
            "External DetectionWorker was not found. Set detection/worker_path in settings.ini "
            "or place the compiled worker in the DetectionWorker subfolder."
        )

    def probe_detection_worker_device(self, requested: str, timeout_s: float = 30.0) -> tuple[bool, str, str]:
        try:
            program, prefix = self.detection_worker_command()
            result = subprocess.run(
                [program, *prefix, "--probe-device", "--device", str(requested)],
                capture_output=True,
                text=True,
                timeout=max(2.0, float(timeout_s)),
                **hidden_subprocess_kwargs(),
            )
        except subprocess.TimeoutExpired:
            return False, "", f"DetectionWorker device probe timed out after {timeout_s:g}s"
        except Exception as exc:
            return False, "", f"DetectionWorker device probe failed to start: {exc}"
        lines = [line.strip() for line in (result.stdout or "").splitlines() if line.strip().startswith("{")]
        try:
            payload = json.loads(lines[-1]) if lines else {}
        except Exception:
            payload = {}
        if result.returncode == 0 and payload.get("ok"):
            return True, str(payload.get("device", requested)), str(payload.get("device_name", ""))
        detail = str(payload.get("error") or (result.stderr or "").strip() or (result.stdout or "").strip() or f"exit code {result.returncode}")
        return False, "", detail[:500]

    def resolve_detection_device_for_launch(self) -> str | None:
        requested = self.detect_device_combo.currentText().strip().lower() if hasattr(self, "detect_device_combo") else "auto"
        ok, resolved, detail = self.probe_detection_worker_device(requested)
        if ok:
            if requested == 'auto':
                self.detect_device_combo.setResolution('auto', resolved or 'pending')
            return resolved or requested
        if requested == "auto":
            # A correctly built worker resolves auto to CPU when no accelerator is available.
            QMessageBox.critical(self, "Detection worker unavailable", detail)
            return None
        answer = QMessageBox.question(
            self,
            "Requested detection device unavailable",
            f"DetectionWorker cannot use {requested}:\n{detail}\n\nFall back to CPU for this run?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return None
        ok, resolved, cpu_detail = self.probe_detection_worker_device("cpu")
        if not ok:
            QMessageBox.critical(self, "CPU worker unavailable", cpu_detail)
            return None
        if hasattr(self, "detect_device_combo"):
            self.detect_device_combo.setCurrentText("cpu")
        self.settings.setValue("detection/device", "cpu")
        return resolved or "cpu"

    def start_single_detection(self) -> None:
        if self.detect_mode_combo.currentData() == "replay":
            self.detection_ui.start_replay()
            return
        if self.session.video_path is None:
            QMessageBox.information(self, "No video", "Open a video before starting detection.")
            return
        output_dir = Path(self.detect_output_edit.text().strip() or str(DETECTION_RESULTS_DIR))
        self.start_detection_process(Path(self.session.video_path), output_dir)

    def start_detection_process(self, video_path: Path, output_dir: Path, *, batch_dialog: BatchDetectionDialog | None = None) -> QProcess | None:
        if batch_dialog is None and self.detection_process is not None and (self.detection_process.property("launch_pending") or self.detection_process.state() != QProcess.ProcessState.NotRunning):
            QMessageBox.information(self, "Detection running", "Stop the current detection process first.")
            return self.detection_process
        prepared = self.detection_ui.prepare_launch(video_path, output_dir, batch_dialog)
        if prepared is None:
            return None
        video_path, output_dir, mode_args, mode = prepared
        output_dir.mkdir(parents=True, exist_ok=True)
        self.settings.setValue("detection/output_dir", config_path_value(output_dir.parent))
        if hasattr(self, "detect_model_edit"):
            self.settings.setValue("detection/model_path", config_path_value(self.detect_model_edit.text().strip()))
        launch_device = "cpu" if mode == "replay" else self.resolve_detection_device_for_launch()
        if launch_device is None:
            Path(mode_args[mode_args.index('--postprocess-config') + 1]).unlink(missing_ok=True)
            return None
        if mode != "replay" and hasattr(self, "detect_device_combo"):
            self.settings.setValue("detection/device", self.detect_device_combo.currentText())
        if hasattr(self, "detect_pipeline_combo"):
            self.settings.setValue("detection/pipeline", self.detect_pipeline_combo.currentText())
        if hasattr(self, "detect_half_check"):
            self.settings.setValue("detection/half", int(self.detect_half_check.isChecked()))
        if hasattr(self, "detect_show_frame_check"):
            self.settings.setValue("detection/show_frame", int(self.detect_show_frame_check.isChecked()))
        if hasattr(self, "detect_batch_size_spin"):
            self.settings.setValue("detection/yolo_batch_size", int(self.detect_batch_size_spin.value()))
        if hasattr(self, "detect_batch_wait_spin"):
            self.settings.setValue("detection/batch_wait_s", f"{float(self.detect_batch_wait_spin.value()):.2f}")
        if hasattr(self, "detect_predict_workers_spin"):
            self.settings.setValue("detection/predict_workers", int(self.detect_predict_workers_spin.value()))
        self.settings.sync()
        control = temporary_worker_file('run', '.ctl')
        proc = QProcess(self)
        proc.setProperty("detection_job", True)
        proc.setProperty("detection_mode", mode)
        proc.setProperty("video_path", str(video_path))
        proc.setProperty("auto_load_empty", bool(batch_dialog is None
            and self.detection_ui.session_is_empty() and self.session.video_path is not None
            and Path(self.session.video_path).resolve() == video_path.resolve()))
        proc.setProperty("launch_pending", True)
        try:
            worker_program, worker_prefix_args = self.detection_worker_command()
        except Exception as exc:
            proc.setProperty("launch_pending", False)
            proc.deleteLater()
            QMessageBox.critical(self, "Detection worker unavailable", str(exc))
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
            self.detect_model_edit.text().strip() if hasattr(self, "detect_model_edit") else str(DEFAULT_MODEL_PATH),
            "--device",
            launch_device,
            "--control-file",
            str(control),
            "--progress-interval",
            str(self.settings.value("detection/progress_interval", "0.25")),
            "--partial-interval",
            str(self.settings.value("detection/partial_interval", "2.0")),
            "--yolo-batch-size",
            str(self.settings.value("detection/yolo_batch_size", PERFORMANCE_DEFAULTS["detection/yolo_batch_size"])),
            "--batch-wait",
            str(self.settings.value("detection/batch_wait_s", "0.10")),
            "--predict-workers",
            str(self.settings.value("detection/predict_workers", PERFORMANCE_DEFAULTS["detection/predict_workers"])),
            "--pipeline",
            str(self.settings.value("detection/pipeline", "track_batch")),
            "--yolo-conf", str(self.detect_yolo_conf.value()),
            "--yolo-iou", str(self.detect_yolo_iou.value()),
            "--yolo-imgsz", str(self.detect_yolo_imgsz.value()),
            "--yolo-max-det", str(self.detect_yolo_max_det.value()),
            "--class-names", json.dumps(self.model_class_names,ensure_ascii=True,separators=(',',':')),
            "--yolo-nms", str(self.detect_yolo_nms.currentData()),
            *(['--yolo-augment'] if self.detect_yolo_augment.isChecked() else []),
            *(['--yolo-agnostic-nms'] if self.detect_yolo_agnostic_nms.isChecked() else []),
            "--decode-backend",
            str(self.settings.value("detection/decode_backend", "ffmpeg")),
            "--ffmpeg-path",
            str(self.settings.value("decoder/ffmpeg_path", "ffmpeg")),
            "--ffprobe-path",
            str(self.settings.value("decoder/ffprobe_path", "ffprobe")),
            "--ffmpeg-hwaccel",
            str(self.settings.value("detection/ffmpeg_hwaccel", "none")),
            "--ffmpeg-video-codec",
            str(self.settings.value("detection/ffmpeg_video_codec", "auto")),
            "--ffmpeg-threads",
            str(self.settings.value("detection/ffmpeg_threads", PERFORMANCE_DEFAULTS["detection/ffmpeg_threads"])),
            "--motion-max-dim",
            str(self.settings.value("detection/motion_max_dim", "480")),
            "--reid",
            str(self.settings.value("detection/reid", "0")),
        ]
        if hasattr(self, "detect_half_check") and self.detect_half_check.isChecked():
            args.append("--half")
        if hasattr(self, "detect_show_frame_check") and self.detect_show_frame_check.isChecked():
            args.append("--emit-progress-rows")
        proc.setArguments(args)
        proc.setProperty("stdout_buffer", "")
        proc.setProperty("batch_dialog", batch_dialog)
        proc.setProperty("control_file", str(control))
        proc.setProperty("config_file", mode_args[mode_args.index('--postprocess-config') + 1])
        proc.setProperty("started_at", time.perf_counter())
        proc.readyReadStandardOutput.connect(lambda p=proc: self.handle_detection_stdout(p))
        proc.readyReadStandardError.connect(lambda p=proc: self.handle_detection_stderr(p))
        proc.finished.connect(lambda exit_code, status, p=proc: self.detection_finished(p, exit_code, status))
        proc.errorOccurred.connect(lambda error, p=proc: self.detection_ui.worker_error(p, error))
        if batch_dialog is None:
            self.detection_process = proc
            self.detection_control_file = control
            self.latest_detection_partial_csv = None
            self.temporary_detection_rows_by_frame.clear()
        if batch_dialog is None and hasattr(self, "detect_start_btn"):
            self.detect_start_btn.setEnabled(False)
            self.detect_pause_btn.setEnabled(True)
            self.detect_stop_btn.setEnabled(True)
            self.detect_status_label.setText(f"Starting detection ({proc.property('worker_backend')}): {video_path.name}")
            self.detect_progress.setValue(0)
        def launch_after_roi_release():
            proc.setProperty("launch_pending", False)
            if self.tracking_controller.closed or control.read_text(encoding="utf-8").strip() == "stop":
                self.detection_finished(proc, -1, QProcess.ExitStatus.NormalExit)
                return
            proc.start()

        self.tracking_controller.yolo.stop_then(launch_after_roi_release)
        return proc

    def handle_detection_stdout(self, proc: QProcess) -> None:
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
            self.handle_detection_event(payload, batch=bool(batch_dialog is not None), proc=proc)

    def handle_detection_stderr(self, proc: QProcess) -> None:
        text = bytes(proc.readAllStandardError()).decode("utf-8", errors="replace").strip()
        if text and hasattr(self, "detect_status_label"):
            self.detection_ui.set_status(text[-220:])

    def handle_detection_event(self, payload: dict[str, Any], *, batch: bool = False, proc: QProcess | None = None) -> None:
        if self.detection_ui.handle_event(payload, batch=batch, proc=proc):
            return
        event = str(payload.get("event", ""))
        if event == "started":
            if hasattr(self, "detect_status_label"):
                self.detect_status_label.setText(f"Detection started on {payload.get('device')} ({Path(str(payload.get('video', ''))).name})")
        elif event == "fallback":
            if hasattr(self, "detect_status_label"):
                self.detect_status_label.setText(f"GPU failed, fallback to CPU: {payload.get('error', '')}")
        elif event == "progress":
            frame = safe_int(payload.get("frame"), 0) or 0
            total = safe_int(payload.get("total"), 1) or 1
            if (proc is not None and proc.property("video_path") and self.session.video_path is not None
                    and Path(proc.property("video_path")).resolve() != Path(self.session.video_path).resolve()):
                return
            rows = payload.get("rows", []) or []
            self.temporary_detection_rows_by_frame[int(frame)] = [dict(row, _review_uid=f"detect:{frame}:{i}") for i, row in enumerate(rows) if isinstance(row, dict)]
            if hasattr(self, "detect_progress"):
                self.detect_progress.setValue(max(0, min(100, int(frame * 100 / max(1, total)))))
                rate_text = f" ({float(payload['rate']):.2f}x)" if payload.get("rate") is not None else ""
                self.detection_ui.set_status(f"Detection {payload.get('device')} ({proc.property('worker_backend') if proc else 'worker'}): frame {frame}/{total}{rate_text}")
            show_detection_frame = hasattr(self, "detect_show_frame_check") and self.detect_show_frame_check.isChecked()
            same_video = (self.session.video_path is not None and
                          (proc is None or not proc.property("video_path") or
                           Path(self.session.video_path).resolve() == Path(proc.property("video_path")).resolve()))
            if same_video and not batch and show_detection_frame:
                self.sync_video_to_frame(int(frame), update_panels=False, browse=False)
            elif self.session.video_path is not None and not batch and not self.timer.isActive() and int(frame) == int(self.current_frame):
                self.show_frame(int(self.current_frame), update_panels=False)
        elif event == "partial":
            csv_text = str(payload.get("csv", "")).strip()
            reason = str(payload.get("reason", "running"))
            if csv_text:
                self.latest_detection_partial_csv = Path(csv_text)
            if hasattr(self, "detect_status_label"):
                self.detect_status_label.setText(f"Detection partial {reason}: frame {payload.get('frame', '')}, rows {payload.get('rows', '')}")
            current_csv = Path(self.session.csv_path) if self.session.csv_path is not None else None
            if not batch and reason in {"paused", "stopped"} and self.latest_detection_partial_csv and self.latest_detection_partial_csv.exists() and current_csv != self.latest_detection_partial_csv:
                self.load_detection_result_csv(self.latest_detection_partial_csv)
        elif event == "paused":
            csv_text = str(payload.get("csv", "")).strip()
            if csv_text:
                self.latest_detection_partial_csv = Path(csv_text)
                current_csv = Path(self.session.csv_path) if self.session.csv_path is not None else None
                if not batch and self.latest_detection_partial_csv.exists() and current_csv != self.latest_detection_partial_csv:
                    self.load_detection_result_csv(self.latest_detection_partial_csv)
            if hasattr(self, "detect_status_label"):
                self.detect_status_label.setText(f"Detection paused at frame {payload.get('frame', '')}")
        elif event == "done":
            rows_done = safe_int(payload.get("rows"), 0) or 0
            if rows_done <= 0:
                if hasattr(self, "detect_status_label"):
                    self.detect_status_label.setText(
                        "Detection finished with 0 rows. Check Decoder HW/Codec; use codec=auto for H264/HEVC mixed videos."
                    )
                    self.detect_progress.setValue(0)
                return
            if hasattr(self, "detect_status_label"):
                started = safe_float(proc.property("started_at") if proc is not None else None, math.nan)
                elapsed = time.perf_counter() - started if math.isfinite(started) else math.nan
                elapsed_text = f"{elapsed / 60.0:.1f} min" if math.isfinite(elapsed) and elapsed >= 90 else (f"{elapsed:.1f} s" if math.isfinite(elapsed) else "?")
                self.detect_status_label.setText(f"Detection finished in {elapsed_text}: {payload.get('csv', '')} ({rows_done} rows)")
                self.detect_progress.setValue(100)
            if not batch and payload.get("csv"):
                self.load_detection_result_csv(Path(str(payload.get("csv"))))
        elif event in {"error", "stopped"}:
            if hasattr(self, "detect_status_label"):
                self.detect_status_label.setText(f"{event}: {payload.get('error', '')}")
            csv_text = str(payload.get("csv", "")).strip()
            if csv_text:
                self.latest_detection_partial_csv = Path(csv_text)
            current_csv = Path(self.session.csv_path) if self.session.csv_path is not None else None
            if not batch and self.latest_detection_partial_csv and self.latest_detection_partial_csv.exists() and current_csv != self.latest_detection_partial_csv:
                self.load_detection_result_csv(self.latest_detection_partial_csv)

    def detection_finished(self, proc: QProcess, _exit_code: int, _status) -> None:
        batch_dialog = proc.property("batch_dialog")
        if self.detection_process is proc:
            self.detection_process = None
        if batch_dialog is None and hasattr(self, "detect_start_btn"):
            self.detect_start_btn.setEnabled(True)
            self.detect_pause_btn.setEnabled(False)
            self.detect_stop_btn.setEnabled(False)
            self.detect_pause_btn.setText("Pause")
        try:
            for key in ('control_file', 'config_file'):
                value = proc.property(key)
                if value: Path(str(value)).unlink(missing_ok=True)
        except Exception:
            pass
        if batch_dialog is None:
            self.detection_control_file = None
        if batch_dialog is not None:
            QTimer.singleShot(0, lambda dlg=batch_dialog, p=proc: dlg.process_finished(p, bool(p.property("worker_done"))))

    def toggle_detection_pause(self) -> None:
        if self.detection_control_file is None:
            return
        paused = self.detect_pause_btn.text().lower().startswith("resume")
        self.detection_control_file.write_text("run" if paused else "pause", encoding="utf-8")
        self.detect_pause_btn.setText("Pause" if paused else "Resume")

    def stop_detection_process(self) -> None:
        if self.detection_control_file is not None:
            try:
                self.detection_control_file.write_text("stop", encoding="utf-8")
            except Exception:
                pass
        if self.detection_process is not None and self.detection_process.state() != QProcess.ProcessState.NotRunning:
            proc = self.detection_process
            if hasattr(self, "detect_status_label"):
                self.detect_status_label.setText("Stopping detection and saving partial CSV...")

            def terminate_if_running(p=proc):
                if p.state() != QProcess.ProcessState.NotRunning:
                    if hasattr(self, "detect_status_label"):
                        self.detect_status_label.setText("Detection did not stop cleanly; terminating worker...")
                    try:
                        p.terminate()
                    except Exception:
                        pass

            def kill_if_running(p=proc):
                if p.state() != QProcess.ProcessState.NotRunning:
                    if hasattr(self, "detect_status_label"):
                        self.detect_status_label.setText("Detection worker is stuck; force killing it.")
                    try:
                        p.kill()
                    except Exception:
                        pass

            QTimer.singleShot(1500, terminate_if_running)
            QTimer.singleShot(
                4500,
                kill_if_running,
            )

    def open_batch_detection_dialog(self) -> None:
        if self.batch_dialog is None:
            self.batch_dialog = BatchDetectionDialog(self)
        self.batch_dialog.setWindowModality(Qt.WindowModality.NonModal)
        self.batch_dialog.show()
        self.batch_dialog.raise_()
