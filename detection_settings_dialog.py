"""Detection controls and cache replay UI. No inference libraries are imported here."""
from __future__ import annotations

import copy
import json
import sqlite3
from detection_artifacts import create_run_directory
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, QEvent, Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog,
    QHBoxLayout, QLabel, QLineEdit, QMessageBox, QScrollArea,
    QSizePolicy, QWidget, QAbstractSpinBox,
)


MODES = (("Raw only", "raw-only"), ("Raw + Postprocess", "raw-postprocess"), ("Replay", "replay"))
from detection_config import default_preset
MAIN_PARAMETERS = ("MAIN_DET_CONF_THRESHOLD", "LOW_DET_CONF_THRESHOLD", "MAX_LOST_SECONDS", "RETRIEVAL_WINDOW_SECONDS", "DORMANT_STATIC_SECONDS",
                   "MAX_INTERP_SECONDS", "MAX_DROP_INTERP_SECONDS", "STATIC_RELINK_DIST_FACTOR",
                   "STATIC_MAX_DISPLACEMENT_FACTOR", "HORNET_IDENTITY_MEMORY_SECONDS",
                   "HORNET_POSITION_HOLD_SECONDS", "ASSIGNMENT_AMBIGUITY_MARGIN", "ADJACENT_RESIDUAL_FACTOR")
CACHE_FILTER = "Raw detection cache (*.sqlite *.sqlite3 *.db);;All files (*)"
SETTING_TIPS = {
    "MAIN_DET_CONF_THRESHOLD": 'Replayable confidence threshold for main observations. Cannot restore detections discarded upstream.',
    "LOW_DET_CONF_THRESHOLD": 'Replayable minimum confidence for low-confidence hints. Must not exceed the main threshold.',
    "STABLE_MATCH_DIST_FACTOR": 'Maximum ordinary match distance in box-size units. Smaller values can reduce wrong matches but break tracks.',
    "STABLE_MATCH_IOU_MIN": 'Minimum overlap for ordinary association. Interacts with distance gates; not YOLO NMS IoU.',
    "MATCH_COST_GATE": 'Maximum ordinary assignment cost. Lower values reject more candidate matches.',
    "clear_raw_aliases": 'Release outdated raw-to-stable mappings when a track changes raw ID. Does not tighten matching distances.',
    "guard_missing_owners": 'Missing tracks cannot suppress new observations merely because their old positions overlap.',
    "guard_raw_continuation": 'Check geometry and competing identities even when the upstream raw ID is unchanged.',
    "guard_gap_assignment": 'Reject ambiguous recovery across missing frames, leaving ordinary adjacent-frame matching unchanged.',
    "ASSIGNMENT_AMBIGUITY_MARGIN": 'Association guard: minimum normalized distance advantage over competing matches. Larger values reject more ambiguous identities.',
    "ADJACENT_RESIDUAL_FACTOR": 'Association guard: maximum prediction error in box-size units for short-gap association. Smaller values break more tracks.',
    "gap_recovery": 'Recover identities across missing observations; local results are approximate until Full Verify.',
    "position_hold": 'Emit held positions when observations are missing. Disable to show observed boxes only.',
    "gap_interpolation": 'Fill gaps with estimated boxes; these are not raw observations.',
    "preserve_observed_boxes": 'Preserve the geometry of observed boxes through postprocessing.',
    "conservative_assignment": 'Prefer leaving an ambiguous observation unmatched over a risky identity assignment.',
    "overlap_id_reuse": 'Permit overlap-based identity reuse. Disable to avoid ambiguous overlap assignments.',
    "species_rules": 'Enable class protections and vertical-wall assumptions. Disabling this alone does not create a validated generic preset.',
    "drop_relink": 'Use the existing downward-drop relink rules. Does not change ByteTrack or force gap interpolation.',
    "general_relink": 'Reconnect returning detections to stable IDs using the ordinary relink rules.',
    "duplicate_suppression": 'Suppress duplicate detections and unnecessary new IDs.',
    "hornet_occlusion": 'Enable protection and recovery for bees occluded by hornets.',
    "dormant_static_relink": 'Remember confirmed stationary bees; long-gap recovery requires a close, unambiguous position and size match.',
    "capped_interpolation": 'Cap gap interpolation after a confirmed relink. Disabling permits the original longer gap filling.',
    "separate_identity_memory": 'Keep identity memory without continuing to emit the last position after the short hold.',
    "roi_similarity": 'Compare video ROI appearance during relinking. Requires the original video, not a YOLO rerun.',
    "low_conf_hints": 'Use low-confidence detections as hints for existing tracks.',
    "global_relink": 'Use global relink assignment to resolve competing identity candidates.',
    "post_ignore": 'Enable the final overlap/split-merge cleanup pass.',
    "ghost_rollback": 'Roll back short-lived duplicate or ghost tracks in the final pass.',
    "MAX_LOST_SECONDS": 'Short position-hold window in seconds. Identity memory may last longer.',
    "RETRIEVAL_WINDOW_SECONDS": 'Ordinary relink window in seconds; separate from long stationary memory.',
    "DORMANT_STATIC_SECONDS": 'Stationary identity memory in seconds since the last real detection. Does not fill the gap.',
    "MAX_INTERP_SECONDS": 'Maximum ordinary relink gap eligible for interpolation (seconds). Requires capped interpolation.',
    "MAX_DROP_INTERP_SECONDS": 'Maximum confirmed drop-relink gap eligible for interpolation (seconds).',
    "STATIC_RELINK_DIST_FACTOR": 'Maximum static recovery distance, as a multiple of the shorter box edge. Larger values risk incorrect matches.',
    "STATIC_MAX_DISPLACEMENT_FACTOR": 'Maximum recent displacement to qualify as stationary, relative to the shorter box edge.',
    "HORNET_IDENTITY_MEMORY_SECONDS": 'Identity memory for stationary bees occluded by hornets, in seconds; not a position hold.',
    "HORNET_POSITION_HOLD_SECONDS": 'Maximum position hold after hornet occlusion in seconds, independent of identity memory.',
}


class NoWheelInputs(QObject):
    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Wheel:
            event.ignore()
            return True
        return False


def protect_inputs(root):
    guard = NoWheelInputs(root)
    root._detection_wheel_guard = guard
    for widget in [root, *root.findChildren(QWidget)]:
        if isinstance(widget, (QComboBox, QAbstractSpinBox, QLineEdit)):
            widget.installEventFilter(guard)
            if isinstance(widget, QComboBox):
                widget.view().viewport().installEventFilter(guard)


def configure_status_area(main, grid):
    grid.setAlignment(Qt.AlignmentFlag.AlignTop)
    label = main.detect_status_label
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
    scroll.setToolTip('Unwrapped status text. Scroll horizontally for complete paths; select text to copy. Rate is processing speed relative to real time.')
    grid.addWidget(scroll, 6, 0, 1, 7)
    main.detect_status_scroll = scroll


def mode_combo(parent=None, mode="raw-postprocess"):
    combo = QComboBox(parent)
    for label, value in MODES:
        combo.addItem(label, value)
    combo.setCurrentIndex(max(0, combo.findData(mode)))
    combo.setToolTip('Raw only caches YOLO/tracker output; Raw + Postprocess also creates CSV; Replay reuses a cache without running YOLO.')
    protect_inputs(combo)
    return combo


def cache_metadata(path):
    from raw_detection_cache import read_metadata

    metadata = read_metadata(path)
    if not metadata.get("video_path"):
        raise ValueError("The raw cache has no video_path metadata.")
    video = Path(metadata["video_path"])
    if not video.is_absolute():
        video = Path(path).resolve().parent / video
    if not video.is_file():
        raise ValueError(f"The cache's metadata video is missing: {video}")
    metadata = dict(metadata, video_path=str(video.resolve()))
    if int(metadata.get("last_frame", 0)) < 1:
        raise ValueError("No committed frames are available in this raw cache yet.")
    return metadata


class DetectionUIController(QObject):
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
        from postprocess_lab_ui import PostprocessLabController
        self.lab = PostprocessLabController(self)
        # A cache is a video-scoped input, never an application preference.
        main.settings.remove("detection/raw_cache")
        main.settings.sync()

    def restore_config(self):
        from detection_config import load_config
        try:
            saved = self.main.settings.value("detection/postprocess_config", "")
            values = json.loads(str(saved)) if saved else None
            preset = values["preset"] if values else str(self.main.settings.value("detection/preset", default_preset()))
            self.config = load_config(preset, overrides=values)
        except (ValueError, TypeError, KeyError):
            self.config = load_config()
            self.set_config(self.config)

    def set_config(self, config):
        self.config = copy.deepcopy(config)
        self.main.settings.setValue("detection/preset", config["preset"])
        self.main.settings.setValue("detection/postprocess_config", json.dumps(config, ensure_ascii=False))
        self.main.settings.sync()
        if hasattr(self, 'lab') and (self.lab.b is None or self.lab.b.result.get('config') != config):
            self.lab.config_changed()

    def schedule_model_info(self, *_):
        self.model_info = {}
        self.main.detect_training_btn.setEnabled(False)
        self.main.detect_model_info_label.setText("Model family: — · Training imgsz: —")
        self.model_info_timer.start()
        self.sync_nms_ui()

    def sync_nms_ui(self, *_):
        choice = self.main.detect_yolo_nms.currentData()
        inactive = choice == 'false' or (choice == 'auto' and self.model_info.get('end2end', False))
        self.main.detect_yolo_iou.setEnabled(not inactive)

    def read_model_info(self):
        if self.model_info_process is not None:
            self.model_info_process.kill()
        path = Path(self.main.detect_model_edit.text().strip())
        if not path.is_file():
            return
        request_path = str(path)
        self.main.detect_model_info_label.setText("Reading model metadata…")
        process = QProcess(self)
        self.model_info_process = process
        def done(*_):
            if process is not self.model_info_process:
                process.deleteLater()
                return
            self.model_info_process = None
            payload = {}
            for line in bytes(process.readAllStandardOutput()).decode('utf-8', errors='replace').splitlines():
                try:
                    item = json.loads(line)
                    if item.get('event') == 'model_info':
                        payload = item
                except (ValueError, AttributeError):
                    pass
            if self.main.detect_model_edit.text().strip() == request_path:
                self.model_info = payload
                error = payload.get('error')
                self.main.detect_model_info_label.setText(
                    "Model info unavailable" if error or not payload else
                    f"Model family: {payload.get('family', 'Unknown')} · Training imgsz: {payload.get('training_imgsz') or 'Unknown'}")
                self.main.detect_model_info_label.setToolTip(str(error or "Read from the selected checkpoint, not the renamed file."))
                self.main.detect_training_btn.setEnabled(bool(payload) and not error)
                self.sync_nms_ui()
            process.deleteLater()
        process.finished.connect(done)
        def failed(_):
            if process is self.model_info_process and self.main.detect_model_edit.text().strip() == request_path:
                self.main.detect_model_info_label.setText("Model info unavailable")
        process.errorOccurred.connect(failed)
        program, prefix = self.main.detection_worker_command()
        process.start(program, [*prefix, '--model-info', '--model', request_path])

    def bind_settings(self):
        fields = {
            "mode": "detect_mode_combo", "model_path": "detect_model_edit", "output_dir": "detect_output_edit",
            "device": "detect_device_combo", "pipeline": "detect_pipeline_combo", "half": "detect_half_check",
            "show_frame": "detect_show_frame_check", "yolo_batch_size": "detect_batch_size_spin",
            "batch_wait_s": "detect_batch_wait_spin", "predict_workers": "detect_predict_workers_spin",
            "yolo_conf": "detect_yolo_conf", "yolo_iou": "detect_yolo_iou",
            "yolo_imgsz": "detect_yolo_imgsz", "yolo_max_det": "detect_yolo_max_det",
            "yolo_nms": "detect_yolo_nms", "yolo_augment": "detect_yolo_augment",
            "yolo_agnostic_nms": "detect_yolo_agnostic_nms",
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
                self.main.settings.setValue("detection/" + field, value())
                self.main.settings.sync()
            signal.connect(persist)

    def effective_config(self):
        from detection_config import load_config

        return copy.deepcopy(self.config) if self.config is not None else load_config()

    def open_settings(self):
        if self.dialog is not None and self.dialog.isVisible():
            self.dialog.raise_()
            self.dialog.activateWindow()
            return
        try:
            self.dialog = self.dialog_type(self)
        except (ImportError, ValueError, TypeError, KeyError) as exc:
            QMessageBox.warning(self.main, "Detection settings unavailable", str(exc))
            return
        self.dialog.show()

    def choose_cache(self):
        path, _ = QFileDialog.getOpenFileName(self.main, "Choose upstream raw detection cache", str(self.raw_cache or ""), CACHE_FILTER)
        if path:
            self.mount_cache(path)
        self.cache_btn.setChecked(self.raw_cache is not None)

    def mount_cache(self, path):
        try:
            metadata = cache_metadata(path)
            video = Path(metadata["video_path"]).resolve()
            current = self.main.session.video_path
            if current is not None and Path(current).resolve() != video:
                from detection_artifacts import identical_video_content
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
            self.lab.cache_changed()
            self.show_cache(metadata)
            return True
        except (OSError, ValueError, sqlite3.Error) as exc:
            QMessageBox.warning(self.main, "Invalid raw cache", str(exc))
            return False

    def clear_cache(self):
        self.raw_cache = self.raw_video = None
        self.lab.cache_changed()
        self.main._raw_preview_cache = None
        self.show_cache({})

    def show_cache(self, metadata):
        mounted = self.raw_cache is not None
        self.cache_btn.setChecked(mounted)
        state = "complete" if metadata.get("complete") else "cached prefix"
        self.cache_btn.setToolTip((f"{self.raw_cache}\n{state}; committed through frame {metadata.get('last_frame', '?')}\nChoose another raw cache; File > Detection > Close detaches it."
                                  if mounted else "Choose an upstream SQLite cache for this video. Raw preview is read-only; Replay does not run YOLO."))
        changed = getattr(self, "_displayed_cache", None) != self.raw_cache
        self._displayed_cache = self.raw_cache
        if changed and hasattr(self.main, "update_file_panel"):
            self.main.update_file_panel()
        if self.dialog:
            self.dialog.refresh_state()

    def prepare_launch(self, video, output, batch=None):
        try:
            mode = batch.run_mode if batch is not None else self.main.detect_mode_combo.currentData()
            cache = batch.jobs[batch.current_index].get("raw_cache") if batch is not None else self.raw_cache
            if mode == "replay":
                if not cache:
                    raise ValueError("Replay needs an upstream raw cache. Choose Raw cache… or run Raw only first.")
                metadata = cache_metadata(cache)
                video = Path(metadata["video_path"])
            config = self.effective_config()
            # Each run owns a fresh directory, including its effective config. Reviewed CSVs cannot be overwritten.
            output = Path(output)
            output.mkdir(parents=True, exist_ok=True)
            run_dir = create_run_directory(output, video)
            config_path = run_dir / (run_dir.name + ".postprocess.json")
            config_path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
            args = ["--mode", mode, "--run-name", run_dir.name, "--preset", config["preset"], "--postprocess-config", str(config_path)]
            if mode == "replay":
                args += ["--raw-cache", str(cache)]
                if metadata.get("state") != "complete":
                    args += ["--preview-end", str(metadata["last_frame"])]
                if batch is not None:
                    batch.jobs[batch.current_index]["cached_prefix"] = metadata.get("state") != "complete"
            return Path(video), run_dir, args, mode
        except Exception as exc:
            QMessageBox.warning(self.main, "Detection cannot start", str(exc))
            return None

    def start_replay(self, *, preview=False):
        if self.replay_process is not None:
            self.set_status("A replay is already running.")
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
            output = Path(self.main.detect_output_edit.text().strip() or "detection_results")
            output.mkdir(parents=True, exist_ok=True)
            run_dir = create_run_directory(output, video)
            config_path = run_dir / (run_dir.name + ".postprocess.json")
            config_path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
            control = run_dir / "replay.ctl"
            control.write_text("run", encoding="utf-8")
            program, prefix = self.main.detection_worker_command()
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
            proc.setProperty("stdout_buffer", "")
            proc.setProperty("worker_backend", "source" if prefix else "compiled")
            proc.setProperty("video_path", str(video))
            proc.setProperty("detection_mode", "replay")
            proc.setProperty("is_preview", bool(preview))
            proc.setProperty("auto_load_empty", bool(not preview and self.session_is_empty()
                and self.main.session.video_path is not None
                and Path(self.main.session.video_path).resolve() == video.resolve()))
            proc.setProperty("scope_label", f"cached prefix through frame {endpoint} (incomplete cache)" if incomplete else f"through frame {endpoint}")
            proc.readyReadStandardOutput.connect(lambda: self.read_replay_stdout(proc))
            proc.readyReadStandardError.connect(lambda: self.set_status(bytes(proc.readAllStandardError()).decode("utf-8", errors="replace")[-500:]))
            proc.finished.connect(lambda code, status: self.replay_finished(proc, code))
            proc.errorOccurred.connect(lambda error: self.replay_error(proc, error))
            self.replay_process = proc
            self.result_path = None
            self.load_btn.setEnabled(False)
            self.set_status(f"Starting {'preview' if preview else 'replay'} ({proc.property('worker_backend')}) · {proc.property('scope_label')}")
            proc.start()
            return proc
        except Exception as exc:
            QMessageBox.warning(self.main, "Replay cannot start", str(exc))
            return None

    def set_status(self, text):
        self.detail = str(text).replace("\r", " ")
        if "\n" not in self.detail and " · " in self.detail:
            self.detail = self.detail.replace(" · ", "\n", 1)
        lines = self.detail.splitlines()
        self.detail = "\n".join([lines[0], " · ".join(lines[1:])]) if len(lines) > 1 else self.detail
        self.main.detect_status_label.setText(self.detail)
        self.main.detect_status_label.setToolTip(self.detail)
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
        self.set_status(f"Replay error ({proc.property('worker_backend')}): {proc.errorString()}")
        if error == QProcess.ProcessError.FailedToStart:
            self.replay_finished(proc, -1)

    def worker_error(self, proc, error):
        self.set_status(f"Detection error ({proc.property('worker_backend')}): {proc.errorString()}")
        if error == QProcess.ProcessError.FailedToStart:
            proc.setProperty("launch_pending", False)
            self.main.detection_finished(proc, -1, QProcess.ExitStatus.NormalExit)

    def replay_finished(self, proc, code):
        self.read_replay_stdout(proc, final=True)
        if self.replay_process is not proc:
            return
        self.replay_process = None
        if code != 0 or not proc.property("worker_done"):
            self.set_status(f"Replay stopped or failed ({proc.property('worker_backend')}, exit {code}). {self.detail}")
        control = Path(proc.property("control_file"))
        control.unlink(missing_ok=True)
        if self.dialog:
            self.dialog.refresh_state()
        proc.deleteLater()

    def stop_replay(self):
        if self.replay_process is not None:
            Path(self.replay_process.property("control_file")).write_text("stop", encoding="utf-8")
            self.set_status("Stopping replay…")

    def close(self):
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
        if proc is None or not proc.property("detection_mode"):
            return False
        event = payload.get("event")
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
                        from raw_detection_cache import read_metadata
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
                self.main.temporary_detection_rows_by_frame[fid] = [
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
            csv_path = payload.get("csv") or payload.get("partial_csv")
            if csv_path:
                self.result_path = Path(csv_path)
                self.result_video = proc.property("video_path")
                self.load_btn.setEnabled(True)
            if event == "done":
                proc.setProperty("worker_done", True)
                self.main.detect_progress.setValue(100)
            suffix = f" · {payload['rows']} rows" if "rows" in payload else ""
            result = str(csv_path or payload.get("raw_cache") or "")
            scope = f" · {proc.property('scope_label')}" if proc.property("scope_label") else ""
            self.set_status(f"{event.title()} ({backend}){suffix}{scope} · {result}" + (" · Load result… to review" if csv_path else ""))
            if (event == "done" and csv_path and same_video and proc.property("auto_load_empty")
                    and self.session_is_empty()):
                if self.load_result(confirm=False):
                    self.set_status(f"Done ({backend}){suffix}{scope} · Loaded for review · {result}")
            elif (event == "done" and csv_path and same_video and not proc.property("is_preview")
                  and not proc.property("result_prompted")):
                proc.setProperty("result_prompted", True)
                if QMessageBox.question(self.main, "Detection complete",
                        "The final detection result is ready. Load it now?\n\n"
                        "Existing unsaved annotations must be saved before replacement.",
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                        QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
                    self.load_result(confirm=False)
            return True
        if event == "progress":
            frame, total = int(payload.get("frame", 0)), max(1, int(payload.get("total", 1)))
            self.main.detect_progress.setValue(max(0, min(100, frame * 100 // total)))
            rate = payload.get("rate")
            rate_text = f" ({float(rate):.2f}x)" if rate is not None else ""
            self.set_status(f"Detection {payload.get('device', 'cpu')} ({backend}): frame {frame}/{total}{rate_text}")
            if (proc is not self.replay_process and same_video and self.main.detect_show_frame_check.isChecked()
                    and proc.property("detection_mode") == "raw-only"):
                self.main.sync_video_to_frame(frame, update_panels=False)
            # Separate replay must never replace the raw inference overlay or control state.
            return proc is self.replay_process or proc.property("detection_mode") == "raw-only"
        if event in {"started", "error", "fallback"}:
            self.set_status(f"{event.title()} ({backend}) · {payload.get('error') or payload.get('video') or ''}")
            return True
        return False

    def session_is_empty(self):
        session = self.main.session
        data = getattr(session, "working_df", None)
        return data is not None and data.empty and session.csv_path is None and not session.dirty

    def load_result(self, *, confirm=True):
        if self.result_path is None:
            return
        if not self.main.finish_tracking():
            return
        if self.main.session.dirty:
            QMessageBox.information(self.main, "Unsaved reviewed edits", "Save your reviewed edits before loading a detection result.")
            return
        if not self.result_path.is_file():
            QMessageBox.warning(self.main, "Result missing", str(self.result_path))
            return
        if confirm and QMessageBox.question(self.main, "Load detection result", f"Replace the currently displayed annotations with:\n{self.result_path}\n\nExisting saved CSV files will remain unchanged.",
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        if self.result_video and (self.main.session.video_path is None or Path(self.main.session.video_path).resolve() != Path(self.result_video).resolve()):
            self.main.load_video(Path(self.result_video), refresh=False, auto_open_csv=False)
            if self.main.session.video_path is None or Path(self.main.session.video_path).resolve() != Path(self.result_video).resolve():
                return
        if hasattr(self, 'lab'):
            self.lab.set_option('enabled', False)
        self.main.load_detection_result_csv(self.result_path)
        return self.main.session.csv_path is not None and Path(self.main.session.csv_path).resolve() == self.result_path.resolve()


def install_batch_controls(dialog):
    row = QHBoxLayout()
    dialog.mode_combo = mode_combo(dialog, str(dialog.main.settings.value(
        "detection/batch_mode", dialog.main.detect_mode_combo.currentData())))
    def save_mode(*_):
        dialog.main.settings.setValue("detection/batch_mode", dialog.mode_combo.currentData())
        dialog.main.settings.sync()
    dialog.mode_combo.currentIndexChanged.connect(save_mode)
    row.addWidget(QLabel("Mode:"))
    row.addWidget(dialog.mode_combo)
    row.addWidget(QLabel("Replay reads video paths from cache metadata."), 1)
    dialog.layout().insertLayout(0, row)
    dialog.mode_combo.currentIndexChanged.connect(lambda: dialog.add_btn.setText("Add caches" if dialog.mode_combo.currentData() == "replay" else "Add videos"))
    dialog.add_btn.setText("Add caches" if dialog.mode_combo.currentData() == "replay" else "Add videos")
    protect_inputs(dialog)
    dialog.out_dir_edit.editingFinished.connect(lambda: (
        dialog.main.settings.setValue("detection/output_dir", dialog.out_dir_edit.text()),
        dialog.main.settings.sync()))


def add_batch_caches(dialog, paths=None):
    if paths is None:
        paths, _ = QFileDialog.getOpenFileNames(dialog, "Add upstream raw caches", "", CACHE_FILTER)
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
            existing.add(cache)
        except Exception as exc:
            errors.append(f"{Path(path).name}: {exc}")
    dialog.refresh_table()
    if errors:
        QMessageBox.warning(dialog, "Invalid raw caches", "\n".join(errors))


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
        dialog.run_config = dialog.main.detection_ui.effective_config()
        return True
    except Exception as exc:
        QMessageBox.warning(dialog, "Batch cannot start", str(exc))
        return False
