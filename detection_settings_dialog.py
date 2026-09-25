"""Detection controls and cache replay UI. No inference libraries are imported here."""
from __future__ import annotations

import copy
import json
import sqlite3
import tempfile
from pathlib import Path

from PySide6.QtCore import QObject, QProcess
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QFormLayout,
    QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QScrollArea,
    QSizePolicy, QSpinBox, QVBoxLayout, QWidget,
)


MODES = (("Raw only", "raw-only"), ("Raw + Postprocess", "raw-postprocess"), ("Replay", "replay"))
PRESETS = (("Legacy", "legacy"), ("Bee/Hornet Revised", "bee_hornet_revised"))
MAIN_PARAMETERS = ("MAX_LOST_SECONDS", "RETRIEVAL_WINDOW_SECONDS", "DORMANT_STATIC_SECONDS",
                   "MAX_INTERP_SECONDS", "MAX_DROP_INTERP_SECONDS", "STATIC_RELINK_DIST_FACTOR",
                   "STATIC_MAX_DISPLACEMENT_FACTOR", "HORNET_IDENTITY_MEMORY_SECONDS",
                   "HORNET_POSITION_HOLD_SECONDS")
CACHE_FILTER = "Raw detection cache (*.sqlite *.sqlite3 *.db);;All files (*)"


def mode_combo(parent=None, mode="raw-postprocess"):
    combo = QComboBox(parent)
    for label, value in MODES:
        combo.addItem(label, value)
    combo.setCurrentIndex(max(0, combo.findData(mode)))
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


class DetectionSettingsDialog(QDialog):
    def __init__(self, controller):
        super().__init__(controller.main)
        self.controller = controller
        self.setWindowTitle("Replayable postprocess settings")
        self.resize(570, 660)
        layout = QVBoxLayout(self)
        explanation = QLabel("These switches and parameters can be replayed from the raw cache.\n"
                             "Model, device, pipeline and inference batch settings require a new raw run.\n"
                             "Preview current endpoint → wait for Done → Load result… to inspect boxes and tracks.")
        explanation.setWordWrap(True)
        layout.addWidget(explanation)
        row = QHBoxLayout()
        row.addWidget(QLabel("Preset"))
        self.preset_combo = QComboBox()
        for label, value in PRESETS:
            self.preset_combo.addItem(label, value)
        row.addWidget(self.preset_combo, 1)
        self.reset_btn = QPushButton("Reset")
        self.reset_btn.clicked.connect(self.reset_preset)
        row.addWidget(self.reset_btn)
        self.load_preset_btn = QPushButton("Load preset…")
        self.load_preset_btn.clicked.connect(self.load_preset)
        row.addWidget(self.load_preset_btn)
        layout.addLayout(row)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        layout.addWidget(self.scroll, 1)
        self.info = QLabel("Preview ends at the current video frame. Results load only on request.")
        self.info.setWordWrap(True)
        layout.addWidget(self.info)
        actions = QHBoxLayout()
        self.preview_btn = QPushButton("Preview current endpoint")
        self.apply_btn = QPushButton("Apply Full")
        self.save_btn = QPushButton("Save As…")
        self.save_btn.setToolTip("Save the effective postprocess settings as JSON.")
        self.load_btn = QPushButton("Load result…")
        self.stop_btn = QPushButton("Stop replay")
        self.preview_btn.clicked.connect(lambda: self.run_replay(True))
        self.apply_btn.clicked.connect(lambda: self.run_replay(False))
        self.save_btn.clicked.connect(self.save_as)
        self.load_btn.clicked.connect(controller.load_result)
        self.stop_btn.clicked.connect(controller.stop_replay)
        for button in (self.preview_btn, self.apply_btn, self.stop_btn):
            actions.addWidget(button)
        layout.addLayout(actions)
        footer = QHBoxLayout()
        footer.addWidget(self.save_btn)
        footer.addWidget(self.load_btn)
        close = QPushButton("Use settings / Close")
        close.clicked.connect(self.use_settings)
        footer.addWidget(close)
        layout.addLayout(footer)
        config = controller.effective_config()
        self.preset_combo.setCurrentIndex(max(0, self.preset_combo.findData(config["preset"].replace("-", "_"))))
        self.populate(config)
        self.preset_combo.currentIndexChanged.connect(self.reset_preset)
        self.refresh_state()

    def populate(self, config):
        self.base_config = copy.deepcopy(config)
        self.editors = {}
        content = QWidget()
        form = QFormLayout(content)

        def add_fields(values, prefix):
            for key, value in values.items():
                path = (*prefix, key)
                if isinstance(value, dict):
                    add_fields(value, path)
                    continue
                label = " / ".join(path[1:]).replace("_", " ")
                if isinstance(value, bool):
                    editor = QCheckBox()
                    editor.setChecked(value)
                elif isinstance(value, int) and not key.endswith(("_SECONDS", "_FACTOR")):
                    editor = QSpinBox()
                    editor.setRange(-2147483647, 2147483647)
                    editor.setValue(value)
                elif isinstance(value, (int, float)):
                    editor = QDoubleSpinBox()
                    editor.setDecimals(6)
                    editor.setRange(-1e12, 1e12)
                    editor.setValue(value)
                else:
                    editor = QLineEdit(json.dumps(value, ensure_ascii=False))
                    editor.setToolTip("JSON value")
                editor.setObjectName(".".join(path))
                self.editors[path] = editor
                form.addRow(label, editor)

        for section in ("modules", "parameters"):
            form.addRow(QLabel(section.title()))
            values = config[section]
            if section == "parameters":
                values = {key: values[key] for key in MAIN_PARAMETERS if key in values}
            add_fields(values, (section,))
        self.scroll.setWidget(content)

    def effective_config(self):
        from detection_config import load_config

        config = copy.deepcopy(self.base_config)
        for path, editor in self.editors.items():
            target = config
            for key in path[:-1]:
                target = target[key]
            if isinstance(editor, QCheckBox):
                value = editor.isChecked()
            elif isinstance(editor, (QSpinBox, QDoubleSpinBox)):
                value = editor.value()
            else:
                value = json.loads(editor.text())
            target[path[-1]] = value
        return load_config(preset=self.preset_combo.currentData(), overrides=config)

    def reset_preset(self, *_):
        from detection_config import load_config

        self.populate(load_config(preset=self.preset_combo.currentData()))

    def use_settings(self):
        try:
            self.controller.config = self.effective_config()
        except (ValueError, TypeError, KeyError) as exc:
            QMessageBox.warning(self, "Invalid detection settings", str(exc))
            return
        self.accept()

    def run_replay(self, preview):
        try:
            self.controller.config = self.effective_config()
        except (ValueError, TypeError, KeyError) as exc:
            QMessageBox.warning(self, "Invalid detection settings", str(exc))
            return
        self.controller.start_replay(preview=preview)
        self.refresh_state()

    def save_as(self):
        try:
            config = self.effective_config()
            path, _ = QFileDialog.getSaveFileName(self, "Save effective detection settings", "detection-config.json", "JSON (*.json)")
            if path:
                Path(path).write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
        except (OSError, ValueError, TypeError, KeyError) as exc:
            QMessageBox.warning(self, "Save settings failed", str(exc))

    def load_preset(self):
        from detection_config import load_config

        path, _ = QFileDialog.getOpenFileName(self, "Load detection settings", "", "JSON (*.json)")
        if not path:
            return
        try:
            values = json.loads(Path(path).read_text(encoding="utf-8"))
            config = load_config(values["preset"], overrides=values)
            self.preset_combo.setCurrentIndex(self.preset_combo.findData(config["preset"]))
            self.populate(config)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            QMessageBox.warning(self, "Invalid detection settings", str(exc))

    def refresh_state(self):
        available = bool(self.controller.raw_cache)
        running = self.controller.replay_process is not None
        self.preview_btn.setEnabled(available and not running)
        self.apply_btn.setEnabled(available and not running)
        self.stop_btn.setEnabled(running)
        self.load_btn.setEnabled(self.controller.result_path is not None and not running)
        self.info.setText(self.controller.detail or "Choose a raw cache to preview or apply postprocessing. Results load only on request.")


class DetectionUIController(QObject):
    def __init__(self, main, grid):
        super().__init__(main)
        self.main = main
        self.config = None
        self.raw_cache = None
        self.result_path = None
        self.result_video = None
        self.replay_process = None
        self.dialog = None
        self.detail = ""
        row = QHBoxLayout()
        main.detect_mode_combo = mode_combo(main)
        row.addWidget(QLabel("Detection:"))
        row.addWidget(main.detect_mode_combo)
        settings = QPushButton("Settings…")
        settings.clicked.connect(self.open_settings)
        row.addWidget(settings)
        cache = QPushButton("Raw cache…")
        cache.clicked.connect(self.choose_cache)
        row.addWidget(cache)
        self.load_btn = QPushButton("Load result…")
        self.load_btn.setEnabled(False)
        self.load_btn.clicked.connect(self.load_result)
        row.addWidget(self.load_btn)
        self.cache_label = QLabel("No raw cache")
        self.cache_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.cache_label.setMaximumWidth(240)
        row.addWidget(self.cache_label, 1)
        grid.addLayout(row, 5, 0, 1, 7)
        main.detect_status_label.setWordWrap(True)
        main.detect_model_edit.setToolTip("Upstream model: changing this requires a new raw inference run.")
        main.detect_pipeline_combo.setToolTip("Upstream inference pipeline: changing this requires a new raw run.")

    def effective_config(self):
        from detection_config import load_config

        return copy.deepcopy(self.config) if self.config is not None else load_config(preset="legacy")

    def open_settings(self):
        if self.dialog is not None and self.dialog.isVisible():
            self.dialog.raise_()
            self.dialog.activateWindow()
            return
        try:
            self.dialog = DetectionSettingsDialog(self)
        except (ImportError, ValueError, TypeError, KeyError) as exc:
            QMessageBox.warning(self.main, "Detection settings unavailable", str(exc))
            return
        self.dialog.show()

    def choose_cache(self):
        path, _ = QFileDialog.getOpenFileName(self.main, "Choose upstream raw detection cache", "", CACHE_FILTER)
        if path:
            try:
                metadata = cache_metadata(path)
                self.raw_cache = Path(path)
                self.show_cache(metadata)
            except Exception as exc:
                QMessageBox.warning(self.main, "Invalid raw cache", str(exc))

    def show_cache(self, metadata):
        complete = "complete" if metadata.get("complete") else "cached prefix"
        self.cache_label.setText(f"Cache: {metadata.get('state', 'available')} · {complete} · frame {metadata.get('last_frame', '?')}")
        self.cache_label.setToolTip(str(self.raw_cache or ""))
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
            config = batch.run_config if batch is not None else self.effective_config()
            # Each run owns a fresh directory, including its effective config. Reviewed CSVs cannot be overwritten.
            output = Path(output)
            output.mkdir(parents=True, exist_ok=True)
            run_dir = Path(tempfile.mkdtemp(prefix=f"{mode}_", dir=str(output)))
            config_path = run_dir / "postprocess-config.json"
            config_path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
            args = ["--mode", mode, "--preset", config["preset"].replace("_", "-"), "--postprocess-config", str(config_path)]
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
            run_dir = Path(tempfile.mkdtemp(prefix="preview_" if preview else "replay_", dir=str(output)))
            config_path = run_dir / "postprocess-config.json"
            config_path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
            control = run_dir / "replay.ctl"
            control.write_text("run", encoding="utf-8")
            program, prefix = self.main.detection_worker_command()
            proc = QProcess(self)
            proc.setProgram(program)
            args = [*prefix, "--mode", "replay", "--raw-cache", str(self.raw_cache), "--video", str(video),
                    "--output-dir", str(run_dir), "--preset", config["preset"].replace("_", "-"), "--postprocess-config", str(config_path),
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
        self.detail = text
        self.main.detect_status_label.setText(text)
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
            if not batch:
                self.raw_cache = Path(payload["raw_cache"])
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
            return True
        if event == "progress":
            frame, total = int(payload.get("frame", 0)), max(1, int(payload.get("total", 1)))
            self.main.detect_progress.setValue(max(0, min(100, frame * 100 // total)))
            self.set_status(f"{proc.property('detection_mode')} ({backend}) · frame {frame}/{total}")
            # Separate replay must never replace the raw inference overlay or control state.
            return proc is self.replay_process or proc.property("detection_mode") == "raw-only"
        if event in {"started", "error", "fallback"}:
            self.set_status(f"{event.title()} ({backend}) · {payload.get('error') or payload.get('video') or ''}")
            return True
        return False

    def load_result(self):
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
        if QMessageBox.question(self.main, "Load detection result", f"Replace the currently displayed annotations with:\n{self.result_path}\n\nExisting saved CSV files will remain unchanged.",
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        if self.result_video and (self.main.session.video_path is None or Path(self.main.session.video_path).resolve() != Path(self.result_video).resolve()):
            self.main.load_video(Path(self.result_video), refresh=False, auto_open_csv=False)
            if self.main.session.video_path is None or Path(self.main.session.video_path).resolve() != Path(self.result_video).resolve():
                return
        self.main.load_detection_result_csv(self.result_path)


def install_batch_controls(dialog):
    row = QHBoxLayout()
    dialog.mode_combo = mode_combo(dialog, dialog.main.detect_mode_combo.currentData())
    row.addWidget(QLabel("Mode:"))
    row.addWidget(dialog.mode_combo)
    row.addWidget(QLabel("Replay reads video paths from cache metadata."), 1)
    dialog.layout().insertLayout(0, row)
    dialog.mode_combo.currentIndexChanged.connect(lambda: dialog.add_btn.setText("Add caches" if dialog.mode_combo.currentData() == "replay" else "Add videos"))
    dialog.add_btn.setText("Add caches" if dialog.mode_combo.currentData() == "replay" else "Add videos")


def add_batch_caches(dialog, paths=None):
    if dialog.active_processes:
        return
    if paths is None:
        paths, _ = QFileDialog.getOpenFileNames(dialog, "Add upstream raw caches", "", CACHE_FILTER)
    existing = {str(Path(job["raw_cache"]).resolve()) for job in dialog.jobs if job.get("raw_cache")}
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


def prepare_batch(dialog):
    if dialog.active_processes:
        return False
    try:
        mode = dialog.mode_combo.currentData()
        for job in dialog.jobs:
            if mode == "replay":
                if not job.get("raw_cache"):
                    raise ValueError("Replay requires cache entries. Clear video entries and use Add caches.")
                metadata = cache_metadata(job["raw_cache"])
                job.update(video=metadata["video_path"], total=int(metadata["last_frame"]),
                           cached_prefix=metadata.get("state") != "complete")
            elif job.get("cache_input"):
                raise ValueError("Raw inference requires video entries. Clear cache entries and use Add videos.")
        dialog.run_mode = mode
        dialog.run_config = dialog.main.detection_ui.effective_config()
        return True
    except Exception as exc:
        QMessageBox.warning(dialog, "Batch cannot start", str(exc))
        return False
