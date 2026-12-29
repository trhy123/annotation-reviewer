"""Inference controls and cache replay UI. No inference libraries are imported here."""
from __future__ import annotations
from app.i18n import tr
from ui.file_picker import get_open_file_name
from ui.help_text import help_message, set_help
from ui.pose_profiles import profiles_for, separate_projects

import copy
import json
import sqlite3
import tempfile
from inference.inference_artifacts import create_run_directory
from pathlib import Path
from shiboken6 import isValid

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QEvent, Qt, QTimer
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QLineEdit, QMessageBox, QScrollArea, QSizePolicy, QWidget, QAbstractSpinBox
from ui.widgets import QLabel
from ui.widgets import QCheckBox, QComboBox


MODES = (("Raw only", "raw-only"), ("Raw + Postprocess", "raw-postprocess"), ("Replay", "replay"))


def temporary_worker_file(text, suffix):
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', prefix='annotation-reviewer-', suffix=suffix, delete=False) as file:
        file.write(text)
        return Path(file.name)
MAIN_PARAMETERS = ("MAIN_DET_CONF_THRESHOLD", "LOW_DET_CONF_THRESHOLD", "LOW_CONF_MAX_SECONDS", "MAX_LOST_SECONDS", "RETRIEVAL_WINDOW_SECONDS", "DORMANT_STATIC_SECONDS",
                   "MAX_INTERP_SECONDS", "MAX_DROP_INTERP_SECONDS", "STATIC_RELINK_DIST_FACTOR",
                   "STATIC_MAX_DISPLACEMENT_FACTOR", "HORNET_IDENTITY_MEMORY_SECONDS",
                   "HORNET_POSITION_HOLD_SECONDS", "ASSIGNMENT_AMBIGUITY_MARGIN", "ADJACENT_RESIDUAL_FACTOR")
CACHE_FILTER = "Raw inference cache (*.sqlite *.sqlite3 *.db);;All files (*)"
MODEL_INFO_TIMEOUT_MS = 45000


class NoWheelInputs(QObject):
    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.ToolTip and (
                self.value_tips or bool(watched.property('inferenceValueTip'))):
            update_value_tip(watched)
        if event.type() == QEvent.Type.Wheel:
            event.ignore()
            return True
        return False


def update_value_tip(widget):
    if isinstance(widget, QComboBox):
        text = widget.currentText()
    elif isinstance(widget, QCheckBox):
        text = 'True' if widget.isChecked() else 'False'
    elif hasattr(widget, 'text'):
        text = widget.text()
    else:
        return
    QWidget.setToolTip(widget, tr(str(text) or '--'))


def input_label(text, widget):
    label = QLabel(tr(text))
    set_help(label, str(widget.property('helpText') or widget.toolTip() or '--'))
    widget.setProperty('inferenceValueTip', True)
    return label


def protect_inputs(root, *, value_tips=False):
    guard = NoWheelInputs(root)
    guard.value_tips = value_tips
    root._inference_wheel_guard = guard
    for widget in [root, *root.findChildren(QWidget)]:
        if isinstance(widget, (QComboBox, QAbstractSpinBox, QLineEdit, QCheckBox)):
            if value_tips or bool(widget.property('inferenceValueTip')):
                update_value_tip(widget)
            widget.installEventFilter(guard)
            if isinstance(widget, QComboBox):
                widget.view().viewport().installEventFilter(guard)


def configure_status_area(main, grid):
    grid.setAlignment(Qt.AlignmentFlag.AlignTop)
    label = main.inference_status_label
    grid.removeWidget(label)
    label.setWordWrap(False)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    label.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Preferred)
    label.setMinimumHeight(label.fontMetrics().lineSpacing() * 2 + 4)
    scroll = QScrollArea()
    scroll.setFrameShape(QScrollArea.Shape.NoFrame)
    scroll.setWidgetResizable(True)
    scroll.setWidget(label)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
    scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    scroll.setFixedHeight(label.minimumHeight() + scroll.horizontalScrollBar().sizeHint().height() + 2)
    set_help(scroll, help_message('inference_controller.scroll'))
    grid.addWidget(scroll, 6, 0, 1, 7)
    main.inference_status_scroll = scroll


def mode_combo(parent=None, mode="raw-postprocess"):
    combo = QComboBox(parent)
    for label, value in MODES:
        combo.addItem(label, value)
    combo.setCurrentIndex(max(0, combo.findData(mode)))
    set_help(combo, help_message('inference_controller.combo'))
    protect_inputs(combo)
    return combo


def cache_metadata(path):
    from inference.raw_inference_cache import read_replay_metadata

    _, metadata = read_replay_metadata(path)
    if not metadata.get("video_path"):
        raise ValueError("The raw cache has no video_path metadata.")
    video = Path(metadata["video_path"])
    if not video.is_absolute():
        video = Path(path).resolve().parent / video
    if not video.is_file():
        raise ValueError(f"The cache's metadata video is missing: {video}")
    metadata = dict(metadata, video_path=str(video.resolve()), raw_cache=str(Path(path).resolve()))
    if int(metadata.get("last_frame", 0)) < 1:
        raise ValueError("No committed frames are available in this raw cache yet.")
    return metadata


def replay_roi(window, video, metadata):
    """A separate project for the same movie may have its own saved region."""
    panel = getattr(window, 'region_panel', None)
    project = getattr(window.session, 'metadata', {})
    saved = metadata.get('inference_roi')
    if saved is not None and (not project.get('inference_roi') or separate_projects(project, metadata)):
        return saved
    return (panel.for_video(video) if panel is not None else None) or saved


class InferenceUIController(QObject):
    def __init__(self, main, dialog_type):
        super().__init__(main)
        self.main = main
        self.dialog_type = dialog_type
        self.config = None
        self.draft_config = None
        self.raw_cache = None
        self.raw_video = None
        self.result_path = None
        self.result_video = None
        self.replay_process = None
        self.dialog = None
        self.detail = ""
        self.model_info = {}
        self.model_info_process = None
        self.model_info_timer = QTimer(self)
        self.model_info_timer.setSingleShot(True)
        self.model_info_timer.setInterval(400)
        self.model_info_timer.timeout.connect(self.read_model_info)
        self.restore_config()
        from ui.postprocess_lab import PostprocessLabController
        self.lab = PostprocessLabController(self)
        # A cache is a video-scoped input, never an application preference.
        main.settings.remove("inference/raw_cache")
        main.settings.sync()

    def restore_config(self):
        from inference.inference_config import list_presets, load_config
        from app.settings import read_postprocess_settings, write_postprocess_settings
        from app.config_issues import report
        presets = list_presets()
        try:
            values = read_postprocess_settings(self.main.settings)
            preset = values["preset"] if values is not None else self.main.settings.value("inference/preset")
            self.config = load_config(preset, overrides=values, presets=presets)
            if self.main.settings.contains('inference/postprocess_config'):
                write_postprocess_settings(self.main.settings, self.config)
        except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError) as exc:
            report(self.main.settings.fileName(), exc)
            self.config = load_config(presets=presets)
        if self.config.get('confidence_policy') == 'legacy':
            # Upgrade the editable GUI session, not historical sidecars or reviewed data.
            self.config['confidence_policy'] = 'dual_stream_v1'
            floor = self.main.inference_yolo_conf.value()
            self.config['parameters']['LOW_DET_CONF_THRESHOLD'] = floor
            self.config['parameters']['MAIN_DET_CONF_THRESHOLD'] = max(
                floor, self.config['parameters']['MAIN_DET_CONF_THRESHOLD'])

    def set_config(self, config):
        changed = self.config != config
        self.config = copy.deepcopy(config)
        self.main.settings.setValue("inference/preset", config["preset"])
        from app.settings import write_postprocess_settings
        write_postprocess_settings(self.main.settings, config)
        if config.get('confidence_policy') == 'dual_stream_v1':
            self.main.settings.setValue('inference/yolo_conf', config['parameters']['LOW_DET_CONF_THRESHOLD'])
        self.main.settings.sync()
        self.sync_confidence_controls(config)
        if changed and hasattr(self, 'lab') and (self.lab.b is None or self.lab.b.result.get('config') != config):
            self.lab.config_changed()

    def sync_confidence_controls(self, config=None):
        if not hasattr(self.main, 'inference_main_conf'):
            return
        config = config or self.config
        if config is None:
            return
        main = self.main.inference_main_conf
        main.blockSignals(True)
        main.setValue(config['parameters']['MAIN_DET_CONF_THRESHOLD'])
        main.setEnabled(bool(config['modules']['dual_confidence']))
        main.blockSignals(False)
        if config.get('confidence_policy') == 'dual_stream_v1':
            floor = self.main.inference_yolo_conf
            floor.blockSignals(True)
            floor.setValue(config['parameters']['LOW_DET_CONF_THRESHOLD'])
            floor.blockSignals(False)

    def confidence_controls_changed(self, *_):
        config = copy.deepcopy(self.draft_config or self.config)
        config['confidence_policy'] = 'dual_stream_v1'
        floor = self.main.inference_yolo_conf.value()
        config['parameters']['LOW_DET_CONF_THRESHOLD'] = floor
        config['parameters']['MAIN_DET_CONF_THRESHOLD'] = max(floor, self.main.inference_main_conf.value())
        if self.draft_config is not None and self.dialog is not None:
            self.draft_config = config
            self.dialog.populate(config)
            self.dialog.persist_edits()
        else:
            self.set_config(config)

    def schedule_model_info(self, *_):
        self.model_info = {}
        self.main.inference_training_btn.setEnabled(False)
        self.main.inference_keypoints_btn.setEnabled(False)
        self.main.inference_model_info_label.setText(tr("Model family: — · Training imgsz: —"))
        self.model_info_timer.start()
        self.sync_nms_ui()

    def sync_nms_ui(self, *_):
        choice = self.main.inference_yolo_nms.currentData()
        inactive = choice == 'false' or (choice == 'auto' and self.model_info.get('end2end', False))
        fixed = bool(self.model_info.get('stages') or self.model_info.get('input_size'))
        native = bool(self.model_info.get('stages') or self.model_info.get('backend') == 'torchvision')
        self.main.inference_yolo_iou.setEnabled(not (inactive or self.model_info.get('stages')))
        self.main.inference_yolo_imgsz.setVisible(not fixed)
        self.main.inference_fixed_size.setVisible(fixed)
        if fixed:
            dims = self.model_info.get('input_size')
            self.main.inference_fixed_size.setText(' × '.join(map(str, dims)) if dims else tr('From model'))
        for control in (self.main.inference_yolo_augment, self.main.inference_yolo_agnostic_nms,
                        self.main.inference_yolo_nms):
            control.setEnabled(not (native or fixed))

    def read_model_info(self):
        if self.model_info_process is not None:
            previous = self.model_info_process
            self.model_info_process = None
            previous.kill()
        from app.config import resolve_config_path, DEFAULT_MODEL_PATH, PROJECT_DIR
        def selected_path():
            text = self.main.inference_model_edit.text().strip()
            return resolve_config_path(text, DEFAULT_MODEL_PATH).resolve() if text else None
        path = selected_path()
        if path is None or not path.is_file():
            self.main.inference_model_info_label.setText(tr("Model info unavailable"))
            set_help(self.main.inference_model_info_label, help_message('model.none') if path is None else
                     help_message('model.missing', path=path))
            return
        request_path = str(path)
        self.main.inference_model_info_label.setText(tr("Reading model metadata…"))
        process = QProcess(self)
        self.model_info_process = process
        watchdog = QTimer(process)
        watchdog.setSingleShot(True)
        def done(*_, failure=''):
            if not isValid(process):
                return
            if process is not self.model_info_process:
                process.deleteLater()
                return
            self.model_info_process = None
            watchdog.stop()
            if failure and process.state() != QProcess.ProcessState.NotRunning:
                process.kill()
            payload = {}
            for line in bytes(process.readAllStandardOutput()).decode('utf-8', errors='replace').splitlines():
                try:
                    item = json.loads(line)
                    if item.get('event') == 'model_info':
                        payload = item
                except (ValueError, AttributeError):
                    pass
            if selected_path() == path:
                self.model_info = payload
                if payload.get('pose_names') and getattr(self.main,'pose_panel',None):
                    for names in payload['pose_names'].values():
                        self.main.pose_panel.ensure_styles(names)
                    if getattr(self.main,'tracking_controller',None):
                        self.main.tracking_controller.points.model_ready(payload['pose_names'])
                error = failure or payload.get('error')
                if not payload and not error:
                    error = bytes(process.readAllStandardError()).decode('utf-8', errors='replace').strip() or help_message('model.no_metadata')
                if error or not payload:
                    model_label = tr("Model info unavailable")
                else:
                    family = payload.get('family', 'Unknown')
                    if payload.get('stages'):
                        model_label = tr("{model} · {count} stage(s) · scale {scale}", model=family,
                                         count=len(payload['stages']), scale=payload.get('scale'))
                    elif payload.get('input_size'):
                        model_label = tr("{model} · Input {size}", model=family,
                                         size=' × '.join(map(str, payload['input_size'])))
                    elif payload.get('training_imgsz'):
                        model_label = tr("{model} · Training imgsz {size}", model=family, size=payload['training_imgsz'])
                    else:
                        model_label = tr("{model}", model=family)
                    if payload.get('task') == 'pose' and not payload.get('stages'):
                        model_label += tr(" · Pose")
                self.main.inference_model_info_label.setText(model_label)
                set_help(self.main.inference_model_info_label, str(error or help_message('inference_controller.main_inference_model_info_label')))
                self.main.inference_training_btn.setEnabled(bool(payload) and not error)
                self.main.inference_keypoints_btn.setEnabled(bool(payload.get('pose_names') and payload.get('pose_model_id')))
                region_panel = getattr(self.main, 'region_panel', None)
                if region_panel is not None and region_panel.isVisible():
                    region_panel.refresh_anchors()
                self.sync_nms_ui()
            process.deleteLater()
        process.finished.connect(done)
        def failed(_):
            if process is self.model_info_process:
                done(failure=process.errorString())
        process.errorOccurred.connect(failed)
        watchdog.timeout.connect(lambda: done(failure=help_message('model.timeout')))
        environment = QProcessEnvironment.systemEnvironment()
        environment.insert('CUDA_VISIBLE_DEVICES', '-1')
        environment.insert('PYTHONUNBUFFERED', '1')
        process.setProcessEnvironment(environment)
        process.setWorkingDirectory(str(PROJECT_DIR))
        try:
            program, prefix = self.main.inference_worker_command()
        except (OSError, RuntimeError) as exc:
            done(failure=str(exc))
            return
        process.start(program, [*prefix, '--model-info', '--model', request_path])
        watchdog.start(MODEL_INFO_TIMEOUT_MS)

    def bind_settings(self):
        fields = {
            "mode": "inference_mode_combo", "model_path": "inference_model_edit", "output_dir": "inference_output_edit",
            "device": "inference_device_combo", "pipeline": "inference_pipeline_combo", "half": "inference_half_check",
            "show_frame": "inference_show_frame_check", "yolo_batch_size": "inference_batch_size_spin",
            "batch_wait_s": "inference_batch_wait_spin", "predict_workers": "inference_predict_workers_spin",
            "yolo_conf": "inference_yolo_conf", "yolo_iou": "inference_yolo_iou",
            "yolo_imgsz": "inference_yolo_imgsz", "yolo_max_det": "inference_yolo_max_det",
            "yolo_nms": "inference_yolo_nms", "yolo_augment": "inference_yolo_augment",
            "yolo_agnostic_nms": "inference_yolo_agnostic_nms",
        }
        for key, name in fields.items():
            widget = getattr(self.main, name)
            if isinstance(widget, QComboBox):
                signal = widget.currentIndexChanged
                getter = widget.currentData if key in ("mode", "yolo_nms") else widget.currentText
            elif isinstance(widget, QCheckBox):
                signal, getter = widget.toggled, widget.isChecked
            elif hasattr(widget, "valueChanged"):
                signal, getter = widget.valueChanged, widget.value
            else:
                signal, getter = widget.editingFinished, widget.text
            def persist(*_, field=key, value=getter):
                self.main.settings.setValue("inference/" + field, value())
                self.main.settings.sync()
            signal.connect(persist)

    def effective_config(self):
        from inference.inference_config import load_config

        return copy.deepcopy(self.config) if self.config is not None else load_config()

    def open_settings(self):
        if self.dialog is not None and self.dialog.isVisible():
            self.dialog.raise_()
            self.dialog.activateWindow()
            return
        try:
            self.dialog = self.dialog_type(self)
        except (ImportError, ValueError, TypeError, KeyError) as exc:
            QMessageBox.warning(self.main, tr("Inference settings unavailable"), tr(str(exc)))
            return
        self.dialog.show()

    def choose_cache(self):
        if self.raw_cache is not None:
            self.clear_cache()
            return
        from core.annotation_store import has_embedded_raw
        session = self.main.session
        project = session.last_saved_path or session.annotation_path
        if has_embedded_raw(project):
            answer = QMessageBox.question(
                self.main, tr("Embedded raw detections"), help_message('inference.embedded_raw', path=project),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Yes)
            if answer == QMessageBox.StandardButton.Yes:
                self.mount_cache(project)
                self.cache_btn.setChecked(self.raw_cache is not None)
                return
            if answer == QMessageBox.StandardButton.Cancel:
                self.cache_btn.setChecked(self.raw_cache is not None)
                return
        path, _ = get_open_file_name(self.main, tr("Choose upstream raw inference cache"), str(self.raw_cache or ""), CACHE_FILTER)
        if path:
            self.mount_cache(path)
        self.cache_btn.setChecked(self.raw_cache is not None)

    def mount_cache(self, path):
        try:
            tracking = getattr(self.main, 'tracking_controller', None)
            if (getattr(tracking, 'buffer', None) is not None
                    or getattr(tracking, 'curve_preview', None) is not None):
                raise ValueError('Finish or cancel the manual track edit before opening Raw preview.')
            metadata = cache_metadata(path)
            video = Path(metadata["video_path"]).resolve()
            current = self.main.session.video_path
            if current is not None and Path(current).resolve() != video:
                from inference.inference_artifacts import identical_video_content
                if identical_video_content(current, video):
                    video = Path(current).resolve()
                    metadata = dict(metadata, video_path=str(video))
            data = getattr(self.main.session, "working_df", None)
            if (current is None or Path(current).resolve() != video) and (
                    self.main.session.dirty or (data is not None and not data.empty)):
                raise ValueError("This cache belongs to another video. Open that video first; current annotations have been kept.")
            self.main.preview_raw_cache(Path(path), metadata)
            if self.main.session.video_path is None or Path(self.main.session.video_path).resolve() != video:
                return False
            self.raw_cache, self.raw_video = Path(path).resolve(), video
            self.main._raw_preview_cache = None
            self.lab.cache_changed()
            target = max(1, min(int(self.main.current_frame), int(metadata['last_frame'])))
            self.main.sync_video_to_frame(target, update_panels=True)
            self.show_cache(metadata)
            return True
        except (OSError, ValueError, sqlite3.Error) as exc:
            QMessageBox.warning(self.main, tr("Invalid raw cache"), tr(str(exc)))
            return False

    def clear_cache(self):
        self.raw_cache = self.raw_video = None
        self.main._raw_preview_cache = None
        self.lab.cache_changed()
        self.show_cache({})

    def show_cache(self, metadata):
        mounted = self.raw_cache is not None
        self.cache_btn.setChecked(mounted)
        state = "complete" if metadata.get("complete") else "cached prefix"
        set_help(self.cache_btn, help_message('inference_controller.cache_btn', v0=self.raw_cache, v1=state, v2=metadata.get('last_frame', '?'))
                                  if mounted else help_message('inference_controller.cache_btn_2'))
        changed = getattr(self, "_displayed_cache", None) != self.raw_cache
        self._displayed_cache = self.raw_cache
        if changed and hasattr(self.main, "update_file_panel"):
            self.main.update_file_panel()
        if self.dialog:
            self.dialog.refresh_state()

    def prepare_launch(self, video, output, batch=None):
        try:
            mode = batch.run_mode if batch is not None else self.main.inference_mode_combo.currentData()
            cache = batch.jobs[batch.current_index].get("raw_cache") if batch is not None else self.raw_cache
            if mode == "replay":
                if not cache:
                    raise ValueError("Replay needs an upstream raw cache. Choose Raw cache… or run Raw only first.")
                metadata = cache_metadata(cache)
                video = Path(metadata["video_path"])
            config = self.effective_config()
            # Each run owns a fresh result; effective settings are stored inside it.
            output = Path(output)
            output.mkdir(parents=True, exist_ok=True)
            panel = getattr(self.main, 'region_panel', None)
            job = batch.jobs[batch.current_index] if batch is not None else {}
            beside = bool(job.get('bout') and batch.same_folder_check.isChecked())
            run_dir = output if beside else create_run_directory(output, video)
            if 'roi' in job:
                roi = job['roi']
            elif mode == 'replay':
                roi = replay_roi(self.main, video, metadata)
            else:
                roi = panel.for_video(video) if panel is not None else None
            if job.get('roi_mode') == 'fit':
                config = dict(config, roi_search=job['roi_search'])
            elif roi is not None:
                config = dict(config, inference_roi=roi)
            source = metadata if mode == 'replay' else self.model_info
            profiles = profiles_for(self.main, source)
            if profiles or source.get('pose_profiles'):
                config = dict(config, pose_profiles=profiles)
                if mode != 'replay':
                    config['pose_model_id'] = source['pose_model_id']
            if job.get('image_group'):
                extra = []
                for i in job['image_group']:
                    entry = batch.jobs[i]
                    image = Path(entry['video'])
                    folder = batch.output_dir_for_job(str(image))
                    if not (entry.get('bout') and batch.same_folder_check.isChecked()):
                        folder = create_run_directory(folder,image)
                    extra.append([str(image),str(folder),entry.get('roi')])
                config = dict(config,image_group=extra)
            config_path = temporary_worker_file(json.dumps(config, ensure_ascii=False), '.json')
            args = ["--mode", mode, "--preset", config["preset"], "--postprocess-config", str(config_path)]
            if not beside:
                args += ["--run-name", run_dir.name]
            if job.get('roi_mode') in ('off', 'fit'):
                args += ['--batch-roi', job['roi_mode']]
            if mode == "replay":
                args += ["--raw-cache", str(cache)]
                if metadata.get("state") != "complete":
                    args += ["--preview-end", str(metadata["last_frame"])]
                if batch is not None:
                    batch.jobs[batch.current_index]["cached_prefix"] = metadata.get("state") != "complete"
            return Path(video), run_dir, args, mode
        except Exception as exc:
            QMessageBox.warning(self.main, tr("Inference cannot start"), tr(str(exc)))
            return None

    def start_replay(self, *, preview=False):
        if self.replay_process is not None:
            self.set_status(tr("A replay is already running."))
            return None
        try:
            if not self.raw_cache:
                raise ValueError("Replay needs an upstream raw cache. Choose Raw cache… or run Raw only first.")
            metadata = cache_metadata(self.raw_cache)
            video = Path(metadata["video_path"])
            endpoint = int(metadata["last_frame"])
            if preview:
                current_video = self.main.session.video_path
                if current_video is None or Path(current_video).resolve() != video.resolve():
                    raise ValueError("Open the cache's metadata video before previewing the current endpoint.")
                endpoint = min(endpoint, max(1, int(self.main.current_frame)))
            config = self.effective_config()
            from app.config import resolve_config_path, INFERENCE_RESULTS_DIR
            output = resolve_config_path(self.main.inference_output_edit.text(), INFERENCE_RESULTS_DIR)
            output.mkdir(parents=True, exist_ok=True)
            run_dir = create_run_directory(output, video)
            roi = replay_roi(self.main, video, metadata)
            if roi is not None:
                config = dict(config, inference_roi=roi)
            profiles = profiles_for(self.main, metadata)
            if profiles or metadata.get('pose_profiles'):
                config = dict(config, pose_profiles=profiles)
            config_path = temporary_worker_file(json.dumps(config, ensure_ascii=False), '.json')
            control = temporary_worker_file('run', '.ctl')
            program, prefix = self.main.inference_worker_command()
            proc = QProcess(self)
            proc.setProgram(program)
            args = [*prefix, "--mode", "replay", "--raw-cache", str(self.raw_cache), "--video", str(video),
                    "--output-dir", str(run_dir), "--run-name", run_dir.name, "--preset", config["preset"], "--postprocess-config", str(config_path),
                    "--control-file", str(control)]
            incomplete = metadata.get("state") != "complete"
            if preview or incomplete:
                args += ["--preview-end", str(endpoint)]
            proc.setArguments(args)
            proc.setProperty("control_file", str(control))
            proc.setProperty("config_file", str(config_path))
            proc.setProperty("stdout_buffer", "")
            proc.setProperty("worker_backend", "source" if prefix else "compiled")
            proc.setProperty("video_path", str(video))
            proc.setProperty("inference_mode", "replay")
            proc.setProperty("is_preview", bool(preview))
            proc.setProperty("auto_load_empty", bool(not preview and self.session_is_empty()
                and self.main.session.video_path is not None
                and Path(self.main.session.video_path).resolve() == video.resolve()))
            proc.setProperty("scope_label", f"cached prefix through frame {endpoint} (incomplete cache)" if incomplete else f"through frame {endpoint}")
            proc.readyReadStandardOutput.connect(lambda: self.read_replay_stdout(proc))
            proc.readyReadStandardError.connect(lambda: self.set_status(bytes(proc.readAllStandardError()).decode("utf-8", errors="replace")[-500:]))
            proc.finished.connect(lambda code, status: self.replay_finished(proc, code))
            proc.errorOccurred.connect(lambda error: self.replay_error(proc, error))
            from ui.reviewer_workflows import job_start
            proc.reviewer_job = job_start(self.main, 'inference_replay', self.stop_replay, video)
            self.replay_process = proc
            self.result_path = None
            self.load_btn.setEnabled(False)
            self.set_status(tr('Starting {v0} ({v1}) · {v2}', v0=('preview' if preview else 'replay'), v1=(proc.property('worker_backend')), v2=(proc.property('scope_label'))))
            proc.start()
            return proc
        except Exception as exc:
            QMessageBox.warning(self.main, tr("Replay cannot start"), tr(str(exc)))
            return None

    def set_status(self, text):
        self.detail = str(text).replace("\r", " ")
        if "\n" not in self.detail and " · " in self.detail:
            self.detail = self.detail.replace(" · ", "\n", 1)
        lines = self.detail.splitlines()
        self.detail = "\n".join([lines[0], " · ".join(lines[1:])]) if len(lines) > 1 else self.detail
        self.main.inference_status_label.setText(tr(self.detail))
        self.main.inference_status_label.setToolTip(tr(self.detail))
        if self.dialog:
            self.dialog.refresh_state()

    def read_replay_stdout(self, proc, final=False):
        chunk = bytes(proc.readAllStandardOutput()).decode("utf-8", errors="replace") if proc.isOpen() else ""
        text = str(proc.property("stdout_buffer") or "") + chunk
        lines = text.splitlines()
        tail = lines.pop() if lines and not final and not text.endswith(("\n", "\r")) else ""
        proc.setProperty("stdout_buffer", tail)
        for line in lines:
            try:
                payload = json.loads(line)
            except ValueError:
                continue
            if isinstance(payload, dict):
                self.handle_event(payload, proc=proc)

    def replay_error(self, proc, error):
        self.set_status(tr('Replay error ({v0}): {v1}', v0=(proc.property('worker_backend')), v1=(proc.errorString())))
        if error == QProcess.ProcessError.FailedToStart:
            self.replay_finished(proc, -1)

    def worker_error(self, proc, error):
        if error in (QProcess.ProcessError.Crashed, QProcess.ProcessError.FailedToStart):
            proc.setProperty("worker_error", proc.errorString())
        self.set_status(tr('Inference error ({v0}): {v1}', v0=(proc.property('worker_backend')), v1=(proc.errorString())))
        if error == QProcess.ProcessError.FailedToStart:
            proc.setProperty("launch_pending", False)
            self.main.inference_finished(proc, -1, QProcess.ExitStatus.NormalExit)

    def replay_finished(self, proc, code):
        self.read_replay_stdout(proc, final=True)
        if self.replay_process is not proc:
            return
        self.replay_process = None
        from ui.reviewer_workflows import inference_job_end
        inference_job_end(self.main, proc, code)
        if code != 0 or not proc.property("worker_done"):
            self.set_status(tr('Replay stopped or failed ({v0}, exit {v1}). {v2}', v0=(proc.property('worker_backend')), v1=(code), v2=(self.detail)))
        control = Path(proc.property("control_file"))
        control.unlink(missing_ok=True)
        config = proc.property('config_file')
        if config: Path(config).unlink(missing_ok=True)
        if self.dialog:
            self.dialog.refresh_state()
        proc.deleteLater()

    def stop_replay(self):
        if self.replay_process is not None:
            Path(self.replay_process.property("control_file")).write_text("stop", encoding="utf-8")
            self.set_status(tr("Stopping replay…"))

    def close(self):
        if self.dialog is not None:
            self.dialog.close()
        monitor = getattr(self.main, 'performance_monitor', None)
        if monitor is not None:
            monitor.shutdown()
        self.model_info_timer.stop()
        if self.model_info_process is not None:
            self.model_info_process.kill()
            self.model_info_process.waitForFinished(1000)
        self.lab.close()
        if self.replay_process is not None:
            self.stop_replay()
            self.replay_process.kill()
            self.replay_process.waitForFinished(1000)

    def handle_event(self, payload, *, batch=False, proc=None):
        """Handle new worker events without replacing reviewed data implicitly."""
        if proc is None or not proc.property("inference_mode"):
            return False
        event = payload.get("event")
        job = getattr(proc, 'reviewer_job', None)
        if job:
            if event == 'progress':
                job.update(frame=int(payload.get('frame', 0)), total=int(payload.get('total', 0)))
            elif event in ('paused', 'stopped', 'error'):
                job['phase'] = event
            elif event == 'done' and payload.get('result'):
                job['output'] = Path(payload['result']).name
        if proc.property('review_document_closed'):
            return True
        backend = proc.property("worker_backend") or "worker"
        if payload.get("raw_cache"):
            proc.setProperty("raw_cache", str(payload["raw_cache"]))
            if not batch and (self.main.session.video_path is not None and proc.property("video_path")
                              and Path(self.main.session.video_path).resolve() == Path(proc.property("video_path")).resolve()):
                self.raw_cache = Path(payload["raw_cache"])
                self.raw_video = Path(proc.property("video_path")).resolve() if proc.property("video_path") else None
                metadata = {"state": payload.get("raw_state") or event, "complete": payload.get("raw_complete", False),
                            "last_frame": payload.get("last_frame", payload.get("frame", "?"))}
                if event in {"paused", "done", "stopped"}:
                    try:
                        from inference.raw_inference_cache import read_metadata
                        metadata.update(read_metadata(self.raw_cache))
                    except (OSError, ValueError, sqlite3.Error):
                        pass  # The next event/cache selection can refresh metadata after a worker error.
                self.show_cache(metadata)
        if batch:
            return True
        same_video = (self.main.session.video_path is not None and proc.property("video_path")
                      and Path(self.main.session.video_path).resolve() == Path(proc.property("video_path")).resolve())
        if proc is not self.replay_process and same_video:
            for item in payload.get("preview_frames", []):
                fid = int(item["frame"])
                self.main.temporary_inference_rows_by_frame[fid] = [
                    dict(row, _review_uid=f"detect:{fid}:{index}")
                    for index, row in enumerate(item.get("rows", []))]
        if event == "started":
            self.main._raw_preview_cache = None
            if proc.property("auto_load_empty") is None:
                proc.setProperty("auto_load_empty", bool(same_video and self.session_is_empty()
                                                         and not proc.property("is_preview")))
            self.result_path = None
            self.load_btn.setEnabled(False)
        if event in {"partial", "paused", "done", "stopped"}:
            annotation_path = payload.get("result") or payload.get("partial_result") or payload.get("csv") or payload.get("partial_csv")
            if annotation_path:
                self.result_path = Path(annotation_path)
                self.result_video = proc.property("video_path")
                self.load_btn.setEnabled(True)
            if event == "done":
                proc.setProperty("worker_done", True)
                self.main.inference_progress.setValue(100)
            suffix = f" · {payload['rows']} rows" if "rows" in payload else ""
            result = str(annotation_path or payload.get("raw_cache") or "")
            scope = f" · {proc.property('scope_label')}" if proc.property("scope_label") else ""
            self.set_status(tr('{v0} ({v1}){v2}{v3} · {v4}', v0=(event.title()), v1=(backend), v2=(suffix), v3=(scope), v4=(result)) + (tr(" · Load result… to review") if annotation_path else tr("")))
            if (event == "done" and annotation_path and same_video and proc.property("auto_load_empty")
                    and self.session_is_empty()):
                if self.load_result(confirm=False):
                    self.set_status(tr('Done ({v0}){v1}{v2} · Loaded for review · {v3}', v0=(backend), v1=(suffix), v2=(scope), v3=(result)))
            elif (event == "done" and annotation_path and same_video and not proc.property("is_preview")
                  and not proc.property("result_prompted")):
                proc.setProperty("result_prompted", True)
                if QMessageBox.question(self.main, tr("Inference complete"),
                        tr("The inference annotation file is ready. Load it now?\n\n"
                        "Existing unsaved annotations must be saved before replacement."),
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                        QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
                    self.load_result(confirm=False)
            return True
        if event == "progress":
            frame, total = int(payload.get("frame", 0)), max(1, int(payload.get("total", 1)))
            self.main.inference_progress.setValue(max(0, min(100, frame * 100 // total)))
            rate = payload.get("rate")
            rate_text = f" ({float(rate):.2f}x)" if rate is not None else ""
            self.set_status(tr('Inference {v0} ({v1}): frame {v2}/{v3}{v4}', v0=(payload.get('device', 'cpu')), v1=(backend), v2=(frame), v3=(total), v4=(rate_text)))
            if (proc is not self.replay_process and same_video and self.main.inference_show_frame_check.isChecked()
                    and proc.property("inference_mode") == "raw-only"):
                self.main.sync_video_to_frame(frame, update_panels=False, browse=False)
            # Separate replay must never replace the raw inference overlay or control state.
            return proc is self.replay_process or proc.property("inference_mode") == "raw-only"
        if event in {"started", "error", "fallback"}:
            self.set_status(tr('{v0} ({v1}) · {v2}', v0=(event.title()), v1=(backend), v2=(payload.get('error') or payload.get('video') or '')))
            return True
        return False

    def session_is_empty(self):
        session = self.main.session
        data = getattr(session, "working_df", None)
        return data is not None and data.empty and session.annotation_path is None and not session.dirty

    def load_result(self, *, confirm=True):
        if self.result_path is None:
            return
        if not self.main.finish_tracking():
            return
        if not self.result_path.is_file():
            QMessageBox.warning(self.main, tr("Result missing"), tr(str(self.result_path)))
            return
        if self.main.session.dirty:
            answer = QMessageBox.question(self.main, tr("Unsaved reviewed edits"),
                tr("The review layer has unsaved changes. Save preview does not save the review layer.\nSave it, discard and load the new result, or cancel?"),
                QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel)
            if answer == QMessageBox.StandardButton.Cancel:
                return
            if answer == QMessageBox.StandardButton.Save:
                enabled = self.lab.enabled
                self.lab.enabled = False
                try:
                    self.main.save_current_annotations()
                finally:
                    self.lab.enabled = enabled
                if self.main.session.dirty:
                    self.set_status(tr("Review save pending or cancelled. After saving finishes, click Load result again."))
                    return
        if confirm and QMessageBox.question(self.main, tr("Load annotation file"), tr('Replace the currently displayed annotations with:\n{v0}\n\nExisting saved result files will remain unchanged.', v0=(self.result_path)),
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        if self.result_video and (self.main.session.video_path is None or Path(self.main.session.video_path).resolve() != Path(self.result_video).resolve()):
            self.main.load_video(Path(self.result_video), refresh=False, auto_open_csv=False)
            if self.main.session.video_path is None or Path(self.main.session.video_path).resolve() != Path(self.result_video).resolve():
                return
        if hasattr(self, 'lab'):
            self.lab.set_option('enabled', False)
        self.main.load_inferred_annotations(self.result_path)
        return self.main.session.annotation_path is not None and Path(self.main.session.annotation_path).resolve() == self.result_path.resolve()


def install_batch_controls(dialog):
    row = QHBoxLayout()
    dialog.mode_combo = mode_combo(dialog, str(dialog.main.settings.value(
        "inference/batch_mode", dialog.main.inference_mode_combo.currentData())))
    def save_mode(*_):
        dialog.main.settings.setValue("inference/batch_mode", dialog.mode_combo.currentData())
        dialog.main.settings.sync()
    dialog.mode_combo.currentIndexChanged.connect(save_mode)
    row.addWidget(QLabel(tr("Mode:")))
    row.addWidget(dialog.mode_combo)
    dialog.mode_combo.setToolTip(tr("Replay reads video paths from cache metadata."))
    row.addSpacing(12)
    dialog.layout().insertLayout(0, row)
    dialog.mode_combo.currentIndexChanged.connect(lambda: dialog.add_btn.setText(tr("Add caches" if dialog.mode_combo.currentData() == "replay" else "Add videos")))
    dialog.add_btn.setText(tr("Add caches" if dialog.mode_combo.currentData() == "replay" else "Add videos"))
    from ui import batch_roi
    batch_roi.install(dialog, row)
    protect_inputs(dialog)
    dialog.out_dir_edit.editingFinished.connect(lambda: (
        dialog.main.settings.setValue("inference/output_dir", dialog.out_dir_edit.text()),
        dialog.main.settings.sync()))


def add_batch_caches(dialog, paths=None):
    if paths is None:
        paths, _ = QFileDialog.getOpenFileNames(dialog, tr("Add upstream raw caches"), "", tr(CACHE_FILTER))
    existing = {str(Path(job["raw_cache"]).resolve()) for job in dialog.jobs if job.get("raw_cache") and not job.get("removed")}
    errors = []
    for path in paths:
        try:
            cache = str(Path(path).resolve())
            if cache in existing:
                continue
            metadata = cache_metadata(cache)
            dialog.jobs.append({"video": metadata["video_path"], "raw_cache": cache, "cache_input": True, "status": "pending",
                                "frame": 0, "total": int(metadata["last_frame"]), "output": cache, "done": False,
                                "cached_prefix": metadata.get("state") != "complete"})
            from ui import batch_roi
            batch_roi.resolve(dialog, dialog.jobs[-1])
            existing.add(cache)
        except Exception as exc:
            errors.append(f"{Path(path).name}: {exc}")
    dialog.refresh_table()
    if errors:
        QMessageBox.warning(dialog, tr("Invalid raw caches"), tr("\n".join(errors)))


def prepare_batch(dialog, indices=None):
    try:
        mode = dialog.mode_combo.currentData()
        for index, job in enumerate(dialog.jobs):
            if job.get("removed") or (indices is not None and index not in indices):
                continue
            if mode == "replay":
                if not job.get("raw_cache"):
                    raise ValueError("Replay requires cache entries. Remove video entries and use Add caches.")
                metadata = cache_metadata(job["raw_cache"])
                job.update(video=metadata["video_path"], total=int(metadata["last_frame"]),
                           cached_prefix=metadata.get("state") != "complete")
            elif job.get("cache_input"):
                raise ValueError("Raw inference requires video entries. Remove cache entries and use Add videos.")
        dialog.run_mode = mode
        dialog.run_config = dialog.main.inference_ui.effective_config()
        return True
    except Exception as exc:
        QMessageBox.warning(dialog, tr("Batch cannot start"), tr(str(exc)))
        return False
