from __future__ import annotations
from app.i18n import bind_item_text, tr
from ui.file_picker import get_open_file_name
from ui.help_text import help_message, set_help
from PySide6.QtCore import QItemSelectionModel
from PySide6.QtCore import QProcess
from PySide6.QtCore import QTimer
from PySide6.QtCore import Qt
from ui.widgets import QAction
from PySide6.QtGui import QColor
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QAbstractItemView
from PySide6.QtWidgets import QApplication
from ui.widgets import QCheckBox
from ui.widgets import QDialog
from PySide6.QtWidgets import QDoubleSpinBox
from PySide6.QtWidgets import QFileDialog
from PySide6.QtWidgets import QHBoxLayout
from PySide6.QtWidgets import QHeaderView
from ui.widgets import QLabel
from PySide6.QtWidgets import QMessageBox
from ui.widgets import QPlainTextEdit
from PySide6.QtWidgets import QProgressBar
from ui.widgets import QPushButton
from PySide6.QtWidgets import QSpinBox
from ui.widgets import QTableWidget
from PySide6.QtWidgets import QTableWidgetItem
from PySide6.QtWidgets import QVBoxLayout
from PySide6.QtWidgets import QWidget
from ui import batch_roi
from ui.inference_controller import MAIN_PARAMETERS
from ui.inference_controller import add_batch_caches
from ui.inference_controller import input_label
from ui.inference_controller import install_batch_controls
from ui.inference_controller import prepare_batch
from ui.inference_controller import protect_inputs
from pathlib import Path
from core.reviewer_core import VIDEO_EXTENSIONS, IMAGE_EXTENSIONS
from core.reviewer_core import safe_int
from typing import Any
from media.video_frame_reader import OrdinalVideoCapture
import copy
import cv2
import json
import time
from app.config import DEFAULT_INFERENCE_OUTPUT_CONFIG, INFERENCE_RESULTS_DIR, SCRIPT_DIR, config_path_value, resolve_config_path, video_file_filter
from ui.tables import ClipNoEllipsisDelegate, DropVideoTableWidget, TABLE_SOURCE_ROW_ROLE, apply_table_item_alignment, configure_table_headers, schedule_configured_table_sort, table_row_for_source_index
from ui.widgets import QLineEdit, SimpleIntEdit, QComboBox


class BatchInferenceDialog(QDialog):
    def __init__(self, parent: "MainWindow"):
        super().__init__(parent)
        self.main = parent
        self.setWindowTitle(tr("Batch inference"))
        self.resize(1180, 700)
        self.process: QProcess | None = None
        self.active_processes: dict[QProcess, int] = {}
        self.current_index = -1
        self.next_index = 0
        self.queue_order: list[int] = []
        self._dispatching = False
        self.paths: list[str] = []
        self.jobs: list[dict[str, Any]] = []
        self.completed_indices: set[int] = set()
        self.stop_requested = False
        self.started_at = 0.0
        from inference.resources import SystemResources
        self.resource_monitor = SystemResources()
        self.measured_resources = {}
        self.gpu_resource_samples = {}
        self.adaptive_batch_limit = None
        self.destroyed.connect(self.resource_monitor.close)
        self.summary_timer = QTimer(self)
        self.summary_timer.setInterval(1000)
        self.summary_timer.timeout.connect(self.update_batch_summary)
        layout = QVBoxLayout(self)
        self.table = DropVideoTableWidget()
        self.table.setColumnCount(6)
        self.table.setHorizontalHeaderLabels(["Progress", "Frames", "Video", "Output", "Order", "ROI"])
        configure_table_headers(self.table)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.filesDropped.connect(self.add_video_paths)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setStretchLastSection(False)
        self.table.setColumnWidth(0, 75)
        self.table.setColumnWidth(1, 75)
        self.table.setColumnWidth(2, 388)
        self.table.setColumnWidth(3, 388)
        self.table.setColumnWidth(4, 55)
        self.table.setColumnWidth(5, 147)
        self.table.horizontalHeader().moveSection(5, 2)
        self.table.setHorizontalScrollMode(QTableWidget.ScrollMode.ScrollPerPixel)
        self.table.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.table.setWordWrap(False)
        self.table.setItemDelegate(ClipNoEllipsisDelegate(self.table))
        self.table.verticalHeader().setDefaultSectionSize(26)
        self.main.register_table_widget(self.table, "batch_detection")
        self.table.horizontalHeader().moveSection(self.table.horizontalHeader().visualIndex(4), 0)
        copy_action = QAction(tr("Copy"), self)
        copy_action.setShortcut(QKeySequence("Ctrl+C"))
        copy_action.triggered.connect(self.copy_selected_cells)
        self.table.addAction(copy_action)
        layout.addWidget(self.table, 1)
        row = QHBoxLayout()
        self.add_btn = QPushButton(tr("Add media"))
        self.clear_btn = QPushButton(tr("Remove"))
        self.out_dir_edit = QLineEdit(self.main.display_file_path(resolve_config_path(self.main.settings.value("inference/output_dir", DEFAULT_INFERENCE_OUTPUT_CONFIG), INFERENCE_RESULTS_DIR)))
        self.browse_btn = QPushButton(tr("Choose"))
        self.start_btn = QPushButton(tr("Start processing"))
        self.delay_btn = QPushButton(tr("Delay"))
        self.pause_btn = QPushButton(tr("Pause"))
        self.stop_btn = QPushButton(tr("Stop"))
        self.parallel_spin = SimpleIntEdit()
        self.parallel_spin.setRange(1, 64)
        self.parallel_spin.setFixedWidth(42)
        self.parallel_spin.setValue(max(1, safe_int(self.main.settings.value("inference/parallel_jobs", "2"), 2) or 2))
        self.auto_parallel_check = QCheckBox(tr("Auto"))
        self.auto_parallel_check.setToolTip(tr("Jobs is an upper limit. Auto measures one job at a time through warm-up, reserves its peak RAM / selected-GPU memory before admitting another, and reduces Batch on GPU OOM. Batch=1 can still fail if the model does not fit."))
        self.auto_parallel_check.setChecked(str(self.main.settings.value("inference/auto_parallel_jobs", "0")).lower() not in {"0", "false", "no"})
        self.same_folder_check = QCheckBox(tr("Output beside video"))
        self.same_folder_check.setChecked(str(self.main.settings.value("inference/output_same_video_folder", "0")).lower() not in {"0", "false", "no"})
        self.stop_btn.setEnabled(False)
        self.add_btn.clicked.connect(self.add_videos)
        self.clear_btn.clicked.connect(self.clear_jobs)
        self.browse_btn.clicked.connect(self.choose_output_dir)
        self.start_btn.clicked.connect(self.start_batch)
        self.stop_btn.clicked.connect(self.stop_current)
        self.pause_btn.clicked.connect(self.pause_current)
        self.delay_btn.clicked.connect(self.delay_selected)
        self.table.itemSelectionChanged.connect(self.update_queue_controls)
        remove_action = QAction(tr("Remove selected tasks"), self.table)
        remove_action.setShortcut(QKeySequence("Delete"))
        remove_action.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        remove_action.triggered.connect(self.clear_jobs)
        self.table.addAction(remove_action)
        set_help(self.clear_btn, help_message('inference_dialogs.clear_btn'))
        set_help(self.delay_btn, help_message('inference_dialogs.delay_btn'))
        set_help(self.start_btn, help_message('inference_dialogs.start_btn'))
        set_help(self.pause_btn, help_message('inference_dialogs.pause_btn'))
        set_help(self.stop_btn, help_message('inference_dialogs.stop_btn'))
        self.same_folder_check.toggled.connect(self.sync_output_controls)
        self.parallel_spin.valueChanged.connect(lambda v: self.main.settings.setValue("inference/parallel_jobs", int(v)))
        self.auto_parallel_check.toggled.connect(self.handle_auto_parallel_changed)
        self.same_folder_check.toggled.connect(lambda checked: self.main.settings.setValue("inference/output_same_video_folder", int(checked)))
        self.list_btn = QPushButton(tr("Path list"))
        self.list_btn.clicked.connect(self.import_paths)
        self.list_btn.setToolTip(tr("UTF-8 text file, one video path per line."))
        row.addWidget(self.add_btn)
        row.addWidget(self.list_btn)
        row.addWidget(self.clear_btn)
        row.addStretch()
        folder = QHBoxLayout()
        folder.addWidget(QLabel(tr("Results folder")))
        folder.addWidget(self.out_dir_edit, 1)
        folder.addWidget(self.browse_btn)
        folder.addWidget(self.same_folder_check)
        layout.addLayout(folder)
        row.addWidget(QLabel(tr("Jobs")))
        row.addWidget(self.parallel_spin)
        row.addWidget(self.auto_parallel_check)
        row.addWidget(self.delay_btn)
        row.addWidget(self.start_btn)
        row.addWidget(self.pause_btn)
        row.addWidget(self.stop_btn)
        layout.addLayout(row)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        layout.addWidget(self.progress)
        self.sync_output_controls()
        self.handle_auto_parallel_changed(self.auto_parallel_check.isChecked())
        self.refresh_table()
        install_batch_controls(self)
        self.mode_combo.currentIndexChanged.connect(self.sync_list_button)
        self.sync_list_button()
        self.update_queue_controls()
        from ui.help_text import install_dialog_help
        install_dialog_help(self)

    def add_videos(self) -> None:
        if self.mode_combo.currentData() == "replay":
            add_batch_caches(self)
            return
        paths, _ = QFileDialog.getOpenFileNames(self, tr("Add videos or images"), self.main.remembered_dir("paths/last_video_dir", SCRIPT_DIR), tr(video_file_filter(images=True)))
        self.add_video_paths(paths)

    def sync_list_button(self):
        self.list_btn.setEnabled(self.mode_combo.currentData() != 'replay')

    def import_paths(self):
        path, _ = QFileDialog.getOpenFileName(self, tr("Path list"), "", "Text (*.txt *.lst);;All files (*)")
        if not path:
            return
        try:
            file = Path(path)
            entries = [line.strip().strip('"') for line in file.read_text(encoding='utf-8-sig').splitlines() if line.strip()]
            paths = [(file.parent / entry).resolve() for entry in entries]
            valid = [p for p in paths if p.suffix.lower() in VIDEO_EXTENSIONS | IMAGE_EXTENSIONS and p.is_file()]
            self.add_video_paths([str(p) for p in valid])
            if len(valid) != len(paths):
                QMessageBox.warning(self, tr('Path list'), tr('Skipped invalid paths: {n}', n=len(paths)-len(valid)))
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, tr('Path list'), str(exc))

    def add_video_paths(self, paths: list[str], sources=None) -> None:
        if self.mode_combo.currentData() == "replay":
            add_batch_caches(self, paths)
            return
        existing = {str(Path(job.get("video", "")).resolve()).lower() for job in self.jobs if job.get("video") and not job.get("removed")}
        for path in paths:
            if Path(path).suffix.lower() in VIDEO_EXTENSIONS | IMAGE_EXTENSIONS:
                key = str(Path(path).resolve()).lower()
                if key in existing:
                    continue
                existing.add(key)
                self.main.remember_dir("paths/last_video_dir", path)
                self.jobs.append({
                    "video": str(path),
                    "bout": (sources or {}).get(str(path)),
                    "status": "pending",
                    "frame": 0,
                    "total": self.probe_total_frames(path),
                    "output": "",
                    "done": False,
                })
                batch_roi.resolve(self, self.jobs[-1])
        self.refresh_table()

    def copy_selected_cells(self) -> None:
        ranges = self.table.selectedRanges()
        if not ranges:
            return
        lines = []
        for selection in ranges:
            for row in range(selection.topRow(), selection.bottomRow() + 1):
                values = []
                for col in range(selection.leftColumn(), selection.rightColumn() + 1):
                    item = self.table.item(row, col)
                    values.append(item.text() if item is not None else "")
                lines.append("\t".join(values))
        QApplication.clipboard().setText("\n".join(lines))

    def probe_total_frames(self, path: str | Path) -> int:
        if Path(path).suffix.lower() in IMAGE_EXTENSIONS:
            return 1
        try:
            cap = OrdinalVideoCapture(str(path))
            if cap.isOpened():
                total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
                cap.release()
                return max(0, total)
            cap.release()
        except Exception:
            pass
        return 0

    def selected_job_indices(self):
        return sorted({int(self.table.item(index.row(), 0).data(TABLE_SOURCE_ROW_ROLE))
                       for index in self.table.selectionModel().selectedRows()
                       if self.table.item(index.row(), 0) is not None})

    def sync_queue(self):
        active = set(self.active_processes.values())
        queued = {i for i, job in enumerate(self.jobs) if not job.get("removed")
                  and i not in active and job.get("status", "pending") in {"pending", "paused"}}
        self.queue_order = [i for i in self.queue_order if i in queued]
        self.queue_order.extend(i for i in sorted(queued) if i not in self.queue_order)
        self.paths = [str(job.get("video", "")) for job in self.jobs]

    def order_text(self, index):
        if index in self.active_processes.values():
            return "0"
        return str(self.queue_order.index(index) + 1) if index in self.queue_order else ""

    def update_queue_controls(self):
        selected = self.selected_job_indices()
        targets = selected or [i for i, j in enumerate(self.jobs) if not j.get("removed")]
        if hasattr(self, 'roi_apply'):
            self.roi_apply.setEnabled(any(i not in self.active_processes.values() for i in selected))
        self.clear_btn.setEnabled(bool(selected))
        self.delay_btn.setEnabled(bool(selected))
        self.start_btn.setEnabled(any(self.jobs[i].get("status") not in {"running", "starting", "pausing", "stopping", "removing"} for i in targets))
        actionable = any(self.jobs[i].get("status", "pending") in {"pending", "paused", "pausing", "starting", "running"} for i in targets)
        self.stop_btn.setEnabled(actionable)
        self.pause_btn.setEnabled(actionable)

    def send_control(self, proc, command):
        control = proc.property("control_file")
        if not control:
            return False
        try:
            Path(str(control)).write_text(command, encoding="utf-8")
            index = self.active_processes.get(proc)
            if index is not None:
                self.jobs[index]["control_requested"] = command
            return True
        except OSError as exc:
            QMessageBox.warning(self, tr("Task control failed"), tr(str(exc)))
            return False

    def request_stop(self, proc, index, *, remove=False):
        if not self.send_control(proc, "stop"):
            return
        remove = remove or self.jobs[index].get("remove_requested", False)
        self.jobs[index]["remove_requested"] = remove
        self.jobs[index]["status"] = "removing" if remove else "stopping"
        # Capture these exact processes; later launches must never be killed by an old timer.
        def force(kill=False):
            if proc in self.active_processes and proc.state() != QProcess.ProcessState.NotRunning:
                proc.kill() if kill else proc.terminate()
        QTimer.singleShot(10000, force)
        QTimer.singleShot(30000, lambda: force(True))

    def clear_jobs(self) -> None:
        selected = self.selected_job_indices()
        for index in selected:
            if 'group_owner' in self.jobs[index]:
                self.jobs[index]['remove_requested'] = True
                continue
            proc = next((p for p, i in self.active_processes.items() if i == index), None)
            if proc is not None:
                self.request_stop(proc, index, remove=True)
            else:
                self.jobs[index]["removed"] = True
        self.refresh_table()

    def delay_selected(self):
        self.sync_queue()
        selected = set(self.selected_job_indices())
        tail = [i for i in self.queue_order if i in selected]
        self.queue_order = [i for i in self.queue_order if i not in selected] + tail
        self.refresh_table()

    def pause_current(self):
        selected = self.selected_job_indices()
        targets = set(selected or [i for i, j in enumerate(self.jobs) if not j.get("removed")])
        if not selected:
            self.stop_requested = True
        for proc, index in list(self.active_processes.items()):
            if (index in targets or targets.intersection(self.jobs[index].get('image_group',[]))) and self.jobs[index].get("status") not in {"stopping", "removing", "done"}:
                if self.send_control(proc, "pause"):
                    self.jobs[index]["status"] = "pausing"
        for index in targets - set(self.active_processes.values()):
            if self.jobs[index].get("status", "pending") == "pending":
                self.jobs[index]["status"] = "paused"
        self.refresh_table()

    def sync_output_controls(self) -> None:
        same_folder = self.same_folder_check.isChecked()
        self.out_dir_edit.setEnabled(not same_folder)
        self.browse_btn.setEnabled(not same_folder)

    def handle_auto_parallel_changed(self, checked: bool) -> None:
        self.main.settings.setValue("inference/auto_parallel_jobs", int(checked))
        self.parallel_spin.setEnabled(True)

    def choose_output_dir(self) -> None:
        path = QFileDialog.getExistingDirectory(self, tr("Choose inference output folder"), str(resolve_config_path(self.out_dir_edit.text(), INFERENCE_RESULTS_DIR)))
        if path:
            self.out_dir_edit.setText(self.main.display_file_path(path))
            self.main.settings.setValue("inference/output_dir", config_path_value(path))
            self.main.settings.sync()

    def refresh_table(self) -> None:
        selected = set(self.selected_job_indices())
        self.sync_queue()
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        visible = [(i, j) for i, j in enumerate(self.jobs) if not j.get("removed")]
        self.table.setRowCount(len(visible))
        for row, (index, job) in enumerate(visible):
            values = [self.job_progress_text(job), self.job_frames_text(job), str(job.get("video", "")), str(job.get("output", "")), self.order_text(index), batch_roi.summary(job)]
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(batch_roi.tooltip(job, value) if column == 5 else tr(value))
                if column == 5 and job.get('roi_error'):
                    item.setForeground(QColor('#b34523'))
                item.setData(TABLE_SOURCE_ROW_ROLE, index)
                self.table.setItem(row, column, item)
                if column == 5:
                    bind_item_text(item, 'text', value)
            if index in selected:
                self.table.selectionModel().select(self.table.model().index(row, 0), QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
        self.table.blockSignals(False)
        schedule_configured_table_sort(self.table)
        self.update_queue_controls()

    def update_job_row(self, idx: int) -> None:
        if idx < 0 or idx >= len(self.jobs):
            return
        visual_row = table_row_for_source_index(self.table, idx)
        if visual_row is None:
            self.refresh_table()
            visual_row = table_row_for_source_index(self.table, idx)
        if visual_row is None:
            return
        job = self.jobs[idx]
        values = [
            self.job_progress_text(job),
            self.job_frames_text(job),
            str(job.get("video", "")),
            str(job.get("output", "")),
            self.order_text(idx),
            batch_roi.summary(job),
        ]
        for col, value in enumerate(values):
            item = self.table.item(visual_row, col)
            if item is None:
                item = QTableWidgetItem()
                self.table.setItem(visual_row, col, item)
            item.setText(value)
            item.setToolTip(batch_roi.tooltip(job, value) if col == 5 else tr(value))
            item.setData(TABLE_SOURCE_ROW_ROLE, int(idx))
            apply_table_item_alignment(item, self.table.horizontalHeaderItem(col).text() if self.table.horizontalHeaderItem(col) else "")
        schedule_configured_table_sort(self.table)

    def job_progress_text(self, job: dict[str, Any]) -> str:
        status = str(job.get("status", "pending"))
        if status == "pending":
            return "pending"
        if status == "done":
            return "done 100%"
        if status == "stopped":
            return "stopped"
        if status == "error":
            return "error"
        frame = safe_int(job.get("frame"), 0) or 0
        total = safe_int(job.get("total"), 0) or 0
        if total > 0:
            percent = f"{int(max(0, min(100, frame * 100 / total)))}%"
            return percent if status == "running" else f"{status} {percent}"
        return status

    def job_frames_text(self, job: dict[str, Any]) -> str:
        frame = safe_int(job.get("frame"), 0) or 0
        total = safe_int(job.get("total"), 0) or 0
        return (f"{frame}/{total}" if total > 0 else str(frame)) + (" (cached prefix)" if job.get("cached_prefix") else "")

    def start_batch(self) -> None:
        selected = self.selected_job_indices()
        targets = selected or [i for i, j in enumerate(self.jobs) if not j.get("removed") and j.get("status") != "done"]
        if not targets and not selected:
            targets = [i for i, j in enumerate(self.jobs) if not j.get("removed")]
        if not targets:
            return
        targets = {self.jobs[i].get('group_owner',i) for i in targets}
        launches = [i for i in targets if i not in self.active_processes.values()]
        if not prepare_batch(self, launches):
            return
        if not self.active_processes:
            self.adaptive_batch_limit = None
            self.measured_resources.clear()
        for proc, index in list(self.active_processes.items()):
            if index in targets and self.jobs[index].get("status") in {"paused", "pausing"}:
                if self.send_control(proc, "run"):
                    self.jobs[index]["status"] = "running"
        for index in launches:
            job = self.jobs[index]
            if job.get("status") != "pending":
                job.update(status="pending", frame=0, done=False, remove_requested=False)
            self.completed_indices.discard(index)
        self.sync_queue()
        if selected:
            front = [i for i in self.queue_order if i in targets]
            self.queue_order = front + [i for i in self.queue_order if i not in front]
        self.stop_requested = False
        if not self.started_at:
            self.started_at = time.perf_counter()
        self.summary_timer.start()
        self.refresh_table()
        self.start_more()

    def resource_profile(self):
        return tuple(str(self.main.settings.value(key, "")) for key in (
            "inference/model_path", "inference/device", "inference/half",
            "inference/yolo_imgsz", "inference/pipeline", "inference/predict_workers",
            "inference/yolo_batch_size"))

    def max_parallel_jobs(self) -> int:
        configured = max(1, int(self.parallel_spin.value()))
        if not self.auto_parallel_check.isChecked():
            return max(1, min(configured, len(self.paths) if self.paths else 1))
        from inference.resources import admission_limit
        self.resource_monitor.start()
        active = [self.jobs[index] for index in self.active_processes.values()]
        snapshot = dict(self.resource_monitor.data)
        snapshot['gpus'] = dict(snapshot.get('gpus', {}))
        for uuid, sample in self.gpu_resource_samples.items():
            if time.monotonic()-sample['sampled'] < 3. and sample['sampled'] > snapshot.get('sampled',0):
                snapshot['gpus'][uuid] = sample
        return admission_limit(configured, active, self.resource_profile(),
                               self.measured_resources, snapshot)

    def output_dir_for_job(self, video_path: str) -> Path:
        if self.same_folder_check.isChecked():
            return Path(video_path).parent
        return resolve_config_path(self.out_dir_edit.text(), INFERENCE_RESULTS_DIR)

    def image_group(self,index):
        first = self.jobs[index]
        if (self.run_mode!='raw-postprocess' or Path(first['video']).suffix.lower() not in IMAGE_EXTENSIONS
                or first.get('roi_mode')=='fit'):
            return []
        limit = min(self.main.inference_batch_size_spin.value(),self.adaptive_batch_limit or 64,64)
        group = []
        for i in self.queue_order:
            if len(group)+1>=limit:
                break
            job = self.jobs[i]
            if job.get('status')!='pending':
                continue
            if Path(job['video']).suffix.lower() not in IMAGE_EXTENSIONS or job.get('roi_mode')=='fit':
                break
            if job.get('roi_mode','auto')=='auto':
                batch_roi.resolve(self,job)
            if not job.get('roi_error'):
                group.append(i)
        return group

    def start_more(self) -> None:
        if self.stop_requested or self._dispatching:
            return
        self._dispatching = True
        try:
            self.sync_queue()
            while len(self.active_processes) < self.max_parallel_jobs():
                index = next((i for i in self.queue_order if self.jobs[i].get("status", "pending") == "pending"), None)
                if index is None:
                    break
                self.queue_order.remove(index)
                self.current_index = index
                job = self.jobs[index]
                if not prepare_batch(self, [index]):
                    job["status"] = "error"
                    continue
                if job.get('roi_mode', 'auto') == 'auto':
                    batch_roi.resolve(self, job)
                if job.get('roi_error'):
                    job.update(status='error', output=tr(job['roi_error']))
                    continue
                job['image_group'] = self.image_group(index)
                job["status"] = "starting"
                job["warmed"] = False
                proc = self.main.start_inference_process(Path(job["video"]), self.output_dir_for_job(job["video"]), batch_dialog=self)
                if proc is not None:
                    proc.setProperty("batch_index", index)
                    self.active_processes[proc] = index
                    for i in job['image_group']:
                        self.jobs[i].update(status='running',group_owner=index)
                        self.queue_order.remove(i)
                    job["resource_profile"] = self.resource_profile()
                else:
                    job.update(status="error", output="Inference was not started.")
            self.refresh_table()
        finally:
            self._dispatching = False
        self.update_batch_summary()

    def handle_worker_event(self, payload: dict[str, Any], proc: QProcess | None = None) -> None:
        idx = self.active_processes.get(proc, safe_int(proc.property("batch_index"), -1) if proc is not None else -1)
        if idx is None or idx < 0 or idx >= len(self.jobs):
            video_text = str(payload.get("video") or "")
            for candidate_idx, job in enumerate(self.jobs):
                if video_text and str(job.get("video", "")) == video_text:
                    idx = candidate_idx
                    break
        if idx is None or idx < 0 or idx >= len(self.jobs):
            return
        job = self.jobs[idx]
        event = str(payload.get("event", ""))
        if event=='image_done':
            offset = int(payload['offset'])
            row = [idx,*job['image_group']][offset]
            self.jobs[row].update(status='done',frame=1,total=1,output=payload['result'],raw_cache=payload['result'])
            self.update_job_row(row)
            return
        if self.auto_parallel_check.isChecked():
            if payload.get("resources"):
                resources = dict(payload["resources"])
                job["resources"] = resources
                if resources.get('gpu_uuid') and resources.get('gpu_free') is not None:
                    self.gpu_resource_samples[resources['gpu_uuid']] = dict(
                        free=resources['gpu_free'], total=resources['gpu_total'], sampled=resources['sampled'])
                if payload.get("warmed"):
                    job["warmed"] = True
                    profile = job.get("resource_profile", self.resource_profile())
                    previous = self.measured_resources.get(profile, {})
                    for field in ("gpu_peak", "ram_peak"):
                        resources[field] = max(resources.get(field,0), previous.get(field,0))
                    self.measured_resources[profile] = resources
            if event == "batch_reduced":
                size = max(1, int(payload["batch"]))
                self.adaptive_batch_limit = min(size, self.adaptive_batch_limit or size)
                job["warmed"] = False
                self.info_resource(tr("GPU memory limit: Batch reduced to {v0}. Warming up again.", v0=size))
        if payload.get("raw_cache"):
            job["raw_cache"] = str(payload["raw_cache"])
            job["output"] = str(payload["raw_cache"])
        if proc is not None and proc.property("worker_backend"):
            job["backend"] = proc.property("worker_backend")
        if event == "progress":
            frame = safe_int(payload.get("frame"), 0) or 0
            total = safe_int(payload.get("total"), 1) or 1
            if job.get("status") not in {"pausing", "paused", "stopping", "removing"}:
                job["status"] = "running"
            job["frame"] = frame
            job["total"] = max(total, safe_int(job.get("total"), 0) or 0)
            self.update_job_row(idx)
        elif event == "paused":
            if job.get("status") not in {"stopping", "removing"} and job.get("control_requested") != "run":
                job["status"] = "paused"
            self.update_job_row(idx)
        elif event == "done":
            job["status"] = "done"
            job["frame"] = safe_int(job.get("total"), safe_int(job.get("frame"), 0) or 0) or 0
            job["output"] = str(payload.get("result") or payload.get("csv") or payload.get("raw_cache") or "")
            self.update_job_row(idx)
        elif event == "partial":
            csv_text = str(payload.get("partial_result") or payload.get("result") or payload.get("csv") or "").strip()
            if csv_text:
                job["output"] = csv_text
            frame = safe_int(payload.get("frame"), None)
            if frame is not None:
                job["frame"] = int(frame)
            self.update_job_row(idx)
        elif event in {"error", "stopped"}:
            job["status"] = "error" if event == "error" else "stopped"
            job["output"] = str(payload.get("error", job.get("output", "")))
            self.update_job_row(idx)
        self.update_batch_summary()

    def info_resource(self, text):
        self.auto_parallel_check.setToolTip(text)

    def update_batch_summary(self) -> None:
        visible = [job for job in self.jobs if not job.get("removed")]
        total = sum(max(0, int(job.get("total", 0))) for job in visible)
        processed = sum(max(0, min(int(job.get("frame", 0)), int(job.get("total", 0)))) for job in visible)
        percent = int(processed * 100 / max(1, total))
        self.progress.setValue(percent)
        elapsed = time.perf_counter() - self.started_at if self.started_at else 0
        done = sum(job.get("status") == "done" for job in visible)
        backend = "/".join(sorted({job["backend"] for job in visible if job.get("backend")}))
        self.setWindowTitle(tr('Batch inference ({v0}) - {v1}/{v2} items - {v3}% - {v4:.1f} min - {v5} active', v0=(backend or 'ready'), v1=(done), v2=(len(visible)), v3=(percent), v4=(elapsed/60), v5=(len(self.active_processes))))
        self.sync_queue()
        self.update_queue_controls()
        pending = any(self.jobs[i].get("status", "pending") == "pending" for i in self.queue_order)
        if self.started_at and not self.stop_requested and pending and len(self.active_processes) < self.max_parallel_jobs():
            QTimer.singleShot(0, self.start_more)
        if not self.active_processes and not pending:
            self.summary_timer.stop()
            self.resource_monitor.close()

    def process_finished(self, proc: QProcess, worker_done: bool) -> None:
        index = self.active_processes.pop(proc, None)
        if index is None:
            return
        group = self.jobs[index].pop('image_group',[])
        for i in [index,*group]:
            job = self.jobs[i]
            job.pop('group_owner',None)
            if job.get("remove_requested"):
                job["removed"] = True
            elif job.get("status") == "done" or worker_done and not group:
                job["status"] = "done"
                if job.get("bout") and job.get("output") and self.run_mode != "raw-only":
                    from app.bout_batch import record_result
                    try:
                        record_result(job["bout"], 'annotation_file', job["output"])
                    except (OSError, ValueError, IndexError, KeyError) as exc:
                        job.update(status="error", output=f"{job['output']} · {exc}")
            elif job.get("status") != "error":
                failure = proc.property("worker_error")
                if failure and self.jobs[index].get("status") not in {"stopping", "stopped", "removing"}:
                    job.update(status="error", output=str(failure))
                else:
                    job["status"] = "error" if self.jobs[index].get("status")=="error" else "stopped"
            self.completed_indices.add(i)
        self.refresh_table()
        self.start_more()
        self.update_batch_summary()

    def keyPressEvent(self, event):
        if event.key()==Qt.Key_Escape and self.active_processes:
            self.stop_current()
            return
        super().keyPressEvent(event)

    def stop_current(self) -> None:
        selected = self.selected_job_indices()
        targets = set(selected or [i for i, j in enumerate(self.jobs) if not j.get("removed")])
        if not selected:
            self.stop_requested = True
        for proc, index in list(self.active_processes.items()):
            if index in targets or targets.intersection(self.jobs[index].get('image_group',[])):
                self.request_stop(proc, index)
        for index in targets - set(self.active_processes.values()):
            if self.jobs[index].get("status", "pending") in {"pending", "paused"}:
                self.jobs[index]["status"] = "stopped"
        self.refresh_table()


class CompactDoubleSpinBox(QDoubleSpinBox):
    def textFromValue(self, value):
        return f"{value:.{self.decimals()}f}".rstrip('0').rstrip('.') if self.decimals() else str(int(value))


class InferenceSizeSpinBox(QSpinBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setRange(32, 8192)
        self.setSingleStep(32)
        self.setKeyboardTracking(False)
        self.editingFinished.connect(self.snap)

    def snap(self):
        from inference.model_info import rounded_imgsz
        self.setValue(rounded_imgsz(self.value()))


class ModelTrainingInfoDialog(QDialog):
    def __init__(self, info, parent=None, path=None):
        super().__init__(parent)
        self.setWindowTitle(tr("Model details"))
        self.resize(650, 470)
        layout = QVBoxLayout(self)
        self.path = Path(path) if path else None
        if info.get('stages'):
            description = QLabel(tr('SLEAP runs inside the worker. Scale and cropping come from the model. '
                                    'Select the .arpose file directly on future runs.'))
            description.setWordWrap(True)
            layout.addWidget(description)
        if info.get('task') == 'pose':
            description = QLabel(tr('Review points in Edit → Pose. Choose overlays in Display → Pose.'))
            description.setWordWrap(True)
            layout.addWidget(description)
        lines = [f"Model family: {info.get('family', 'Unknown')}",
                 f"Training imgsz: {info.get('training_imgsz', 'Unknown')}"]
        if info.get('saved_date'):
            lines.append("Checkpoint saved: " + str(info['saved_date']))
        if info.get('checkpoint_epoch') is not None:
            lines.append(f"Checkpoint epoch (zero-based): {info['checkpoint_epoch']}")
        if info.get('logged_epoch') is not None:
            lines.append(f"Training log last epoch: {info['logged_epoch']}")
        if info.get('training_time'):
            lines.append("Recorded training time: " + info['training_time'])
        if not info.get('training_imgsz'):
            lines.pop(1)
        details = {k: v for k, v in info.items() if k in
                   ('task', 'class_names', 'pose_names', 'stages', 'scale', 'crop_size', 'input_size', 'batch', 'train_args')}
        lines.extend(['', json.dumps(details, indent=2, ensure_ascii=False, default=str)])
        text = QPlainTextEdit()
        text.setReadOnly(True)
        text.setPlainText("\n".join(lines))
        layout.addWidget(text)
        if info.get('stages') and self.path and self.path.suffix.lower() == '.ckpt':
            self.pack = QPushButton(tr('Save as a single .arpose file…'))
            self.pack.clicked.connect(self.pack_sleap)
            self.report = QLabel()
            self.report.setWordWrap(True)
            layout.addWidget(self.pack)
            layout.addWidget(self.report)
        self.close_btn = QPushButton(tr("Close"))
        self.close_btn.clicked.connect(self.accept)
        layout.addWidget(self.close_btn)

    def pack_sleap(self):
        pack_sleap_selection(self.parent(), self, self.pack, self.report.setText, self.path)



# Keep each switch next to its thresholds, in processing order within each type.
_POSTPROCESS_ORDER = {
    'General': (
        'dual_confidence', 'MAIN_DET_CONF_THRESHOLD', 'LOW_DET_CONF_THRESHOLD', 'LOW_CONF_MAX_SECONDS',
        'low_conf_hints', 'low_conf_geometry_fallback', 'retain_unconfirmed_observations',
        'fixed_postprocess_nms', 'CUSTOM_NMS_IOU', 'duplicate_suppression', 'preserve_observed_boxes',
        'conservative_assignment', 'MATCH_COST_GATE', 'STABLE_MATCH_DIST_FACTOR', 'STABLE_MATCH_IOU_MIN',
        'ASSIGNMENT_AMBIGUITY_MARGIN', 'ADJACENT_RESIDUAL_FACTOR', 'overlap_id_reuse',
        'clear_raw_aliases', 'guard_missing_owners', 'guard_raw_continuation', 'guard_gap_assignment',
        'roi_similarity', 'general_relink', 'global_relink', 'MAX_LOST_SECONDS', 'RETRIEVAL_WINDOW_SECONDS',
        'gap_recovery', 'position_hold', 'gap_interpolation', 'capped_interpolation', 'MAX_INTERP_SECONDS',
        'post_ignore'),
    'Detection': (
        'species_rules', 'hornet_occlusion', 'separate_identity_memory', 'HORNET_IDENTITY_MEMORY_SECONDS',
        'HORNET_POSITION_HOLD_SECONDS', 'drop_relink', 'MAX_DROP_INTERP_SECONDS', 'ghost_rollback',
        'dormant_static_relink', 'DORMANT_STATIC_SECONDS', 'STATIC_RELINK_DIST_FACTOR',
        'STATIC_MAX_DISPLACEMENT_FACTOR'),
    'Pose': (
        'pose_two_arenas', 'pose_reselect', 'pose_checks', 'POSE_MIN_SCORE', 'POSE_MIN_FRONT_PX',
        'POSE_TURN_DEG', 'pose_interpolation', 'POSE_GAP_MS', 'POSE_ENDPOINT_CONF', 'POSE_GAP_ANGLE',
        'POSE_NEIGHBOR_ANGLE', 'POSE_GAP_MOVE', 'POSE_LENGTH_RATIO'),
}


class _ParameterItem(QTableWidgetItem):
    def __lt__(self, other):
        return self.sort_key < other.sort_key


class InferenceSettingsDialog(QDialog):
    """Draft-only edits; the player previews drafts, never the reviewed store."""
    def __init__(self, controller):
        # An unowned top-level window gets its own Windows taskbar entry.
        super().__init__(None)
        controller.main.destroyed.connect(self.close)
        from inference.inference_config import list_presets
        self.controller = controller
        self.lab = controller.lab
        self._finished = False
        self.opening = {name: copy.deepcopy(getattr(self.lab, name)) for name in
            ('enabled', 'view', 'start', 'end', 'anchor_frame', 'before_seconds', 'after_seconds',
             'stale', 'status', 'trials', 'history', 'focus_anchor', 'focus_key', 'isolate_focus')}
        self.opening_readers = (self.lab.a, self.lab.b)
        self.opening_raw = getattr(controller.main, '_raw_preview_cache', None)
        self.opening_binding = (controller.raw_cache, controller.raw_video)
        self.opening_view_setting = controller.main.settings.value('inference/lab/view', None)
        self.opening_lab_settings = {key: controller.main.settings.value(key) for key in
                                     controller.main.settings.allKeys() if key.startswith('inference/lab/')}
        self.opening_result = (controller.result_path, controller.result_video)
        self.opening_conf_floor = controller.main.settings.value('inference/yolo_conf', None)
        self.opening_conf_value = controller.main.inference_yolo_conf.value()
        controller.draft_config = controller.effective_config()
        self.setWindowTitle(tr("Postprocess settings"))
        self.resize(840, 810)
        layout = QVBoxLayout(self)
        info = QLabel(tr("Click Center here / Update to preview. Apply saves settings; Cancel / × discards parameter edits.\n"
                      "Local replay includes extra context; full replay is needed for final output."))
        info.setWordWrap(True)
        layout.addWidget(info)
        scope = QHBoxLayout()
        self.before_spin, self.after_spin = CompactDoubleSpinBox(), CompactDoubleSpinBox()
        preview_label = QLabel(tr('Preview range:'))
        set_help(preview_label, help_message('inference_dialogs.preview_label'))
        self.before_spin.setRange(0, 3600)
        self.before_spin.setDecimals(1)
        self.before_spin.setValue(self.lab.before_seconds)
        set_help(self.before_spin, help_message('inference_dialogs.before_spin'))
        self.before_spin.valueChanged.connect(self.interval_changed)
        self.after_spin.setRange(0, 3600)
        self.after_spin.setDecimals(1)
        self.after_spin.setValue(self.lab.after_seconds)
        set_help(self.after_spin, help_message('inference_dialogs.after_spin'))
        self.after_spin.valueChanged.connect(self.interval_changed)
        scope.addWidget(preview_label)
        self.anchor_btn = QPushButton(tr("Center here"))
        set_help(self.anchor_btn, help_message('inference_dialogs.anchor_btn'))
        self.anchor_btn.clicked.connect(self.center_here)
        scope.addWidget(self.anchor_btn)
        self.stop_preview_btn = QPushButton(tr("Stop"))
        set_help(self.stop_preview_btn, help_message('inference_dialogs.stop_preview_btn'))
        self.stop_preview_btn.clicked.connect(self.lab.cancel)
        scope.addWidget(self.stop_preview_btn)
        scope.addWidget(input_label(tr('Before (s):'), self.before_spin), alignment=Qt.AlignRight)
        scope.addWidget(self.before_spin)
        scope.addWidget(input_label(tr('After (s):'), self.after_spin), alignment=Qt.AlignRight)
        scope.addWidget(self.after_spin)
        self.loop_check = QCheckBox()
        self.loop_check.setChecked(self.lab.loop)
        set_help(self.loop_check, help_message('inference_dialogs.loop_check'))
        self.loop_check.toggled.connect(lambda value: setattr(self.lab, 'loop', value))
        layout.addLayout(scope)
        view_row = QHBoxLayout()
        self.view_combo = QComboBox()
        set_help(self.view_combo, help_message('inference_dialogs.view_combo'))
        self.view_combo.activated.connect(self.select_view)
        view_row.addWidget(input_label(tr("View:"), self.view_combo))
        view_row.addWidget(self.view_combo, 1)
        self.keep_btn = QPushButton(tr("Keep trial"))
        set_help(self.keep_btn, help_message('inference_dialogs.keep_btn'))
        self.keep_btn.clicked.connect(self.lab.keep_trial)
        view_row.addWidget(self.keep_btn)
        view_row.addWidget(input_label(tr('Loop:'), self.loop_check))
        view_row.addWidget(self.loop_check)
        self.update_btn = QPushButton(tr("Update"))
        set_help(self.update_btn, help_message('inference_dialogs.update_btn'))
        self.update_btn.clicked.connect(lambda: self.run_lab('local'))
        view_row.addWidget(self.update_btn)
        layout.addLayout(view_row)
        schemes = QHBoxLayout()
        self.scheme_combo = QComboBox()
        set_help(self.scheme_combo, help_message('inference_dialogs.scheme_combo'))
        self.scheme_combo.activated.connect(self.compare_scheme)
        schemes.addWidget(input_label(tr("Preset / Trial:"), self.scheme_combo))
        schemes.addWidget(self.scheme_combo, 1)
        self.use_btn = QPushButton(tr("Use reference"))
        set_help(self.use_btn, help_message('inference_dialogs.use_btn'))
        self.use_btn.clicked.connect(self.use_scheme)
        schemes.addWidget(self.use_btn)
        layout.addLayout(schemes)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels([tr(key) for key in ("Parameter", "Type", "Current", "Reference", "Showing")])
        self.table._review_sort_rows = self.sort_parameters
        configure_table_headers(self.table)
        self.table.horizontalHeader().setToolTip(tr("Double-click a column to sort. Double-click again to reverse."))
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        set_help(self.table.horizontalHeaderItem(3), help_message('inference_dialogs.table_horizontalHeaderItem_2'))
        set_help(self.table.horizontalHeaderItem(4), help_message('inference_dialogs.table_horizontalHeaderItem_3'))
        layout.addWidget(self.table, 1)
        self.info = QLabel()
        self.info.setWordWrap(True)
        layout.addWidget(self.info)
        edits = QHBoxLayout()
        self.raw_btn = QPushButton(tr('Raw / Mixed'))
        set_help(self.raw_btn, help_message('inference.preview.raw_mixed'))
        self.raw_btn.clicked.connect(lambda: self.lab.select_view('Mixed' if self.lab.view == 'Raw' else 'Raw'))
        edits.addWidget(self.raw_btn)
        self.changes_btn = QPushButton(tr('Changes'))
        set_help(self.changes_btn, help_message('inference.preview.changes'))
        self.changes_btn.clicked.connect(lambda: self.lab.select_view('Changes'))
        edits.addWidget(self.changes_btn)
        from ui.preview_editing import PreviewEditing
        self.save_preview_btn = QPushButton(tr('Save preview'))
        set_help(self.save_preview_btn, help_message('inference.preview.save'))
        self.save_preview_btn.clicked.connect(lambda: PreviewEditing(self.lab).save())
        edits.addWidget(self.save_preview_btn)
        self.apply_raw_btn = QPushButton(tr('Apply to Raw'))
        set_help(self.apply_raw_btn, help_message('inference.preview.apply_raw'))
        self.apply_raw_btn.clicked.connect(lambda: PreviewEditing(self.lab).apply_to_raw())
        edits.addWidget(self.apply_raw_btn)
        self.reprocess_btn = QPushButton(tr('Reprocess range'))
        set_help(self.reprocess_btn, help_message('inference.preview.reprocess'))
        self.reprocess_btn.clicked.connect(self.lab.reprocess_ranges)
        edits.addWidget(self.reprocess_btn)
        layout.addLayout(edits)
        actions = QHBoxLayout()
        for text, tip, callback in (
            ("Full replay", help_message('inference_dialogs.action'), lambda: self.run_lab('full')),
            ("Previous event", help_message('inference_dialogs.action_3'), lambda: self.lab.jump_event(-1)),
            ("Next event", help_message('inference_dialogs.action_4'), lambda: self.lab.jump_event(1)),
            ("Clear focus", help_message('inference_dialogs.action_5'), self.lab.clear_focus)):
            button = QPushButton(tr(text))
            set_help(button, tip)
            button.clicked.connect(lambda _checked=False, action=callback: action())
            actions.addWidget(button)
        layout.addLayout(actions)
        footer = QHBoxLayout()
        self.load_btn = QPushButton(tr("Load result"))
        set_help(self.load_btn, help_message('inference_dialogs.load_btn'))
        self.load_btn.clicked.connect(self.load_result)
        footer.addWidget(self.load_btn)
        for text, callback in (("Open JSON", self.load_preset), ("Save JSON", self.save_as)):
            button = QPushButton(tr(text))
            set_help(button, help_message('inference_dialogs.button'))
            button.clicked.connect(callback)
            footer.addWidget(button)
        footer.addStretch(1)
        cancel = QPushButton(tr("Cancel"))
        set_help(cancel, help_message('inference_dialogs.cancel'))
        cancel.clicked.connect(self.reject)
        footer.addWidget(cancel)
        apply = QPushButton(tr("Apply / Close"))
        set_help(apply, help_message('inference_dialogs.apply'))
        apply.clicked.connect(self.use_settings)
        footer.addWidget(apply)
        layout.addLayout(footer)
        self.presets = list_presets()
        self.scheme = copy.deepcopy(controller.draft_config)
        self.populate(controller.draft_config)
        self.lab.changed.connect(self.refresh_state)
        self.rebuild_schemes()
        self.refresh_state()
        from ui.help_text import bind_label_help
        bind_label_help(self)
        protect_inputs(self, value_tips=True)

    def populate(self, config):
        from inference.inference_config import preset_tip
        self.base_config = copy.deepcopy(config)
        self.editors = {}
        self.reference_editors = {}
        self.table.setRowCount(0)
        # Include new modules and pose fields even when a preset predates the grouping.
        kinds = {key: kind for kind, keys in _POSTPROCESS_ORDER.items() for key in keys}
        keys = list(dict.fromkeys([*kinds, *config['modules'], *MAIN_PARAMETERS,
                                    *(k for k in config['parameters'] if k.startswith('POSE_'))]))
        for key in keys:
            group = 'modules' if key in config['modules'] else 'parameters'
            if key not in config[group]:
                continue
            kind = kinds.get(key, 'Pose' if key.lower().startswith('pose_') else 'General')
            value = config[group][key]
            row = self.table.rowCount()
            self.table.insertRow(row)
            label = _ParameterItem(tr(key.replace('_', ' ').title()))
            label.key = group, key
            label.kind = kind
            label.setFlags(label.flags() & ~Qt.ItemFlag.ItemIsEditable)
            tip = preset_tip(config['preset'], key)
            self.table.setItem(row, 0, label)
            if isinstance(value, bool):
                editor = QCheckBox()
                editor.setChecked(value)
                signal = editor.toggled
            elif isinstance(value, (int, float)):
                editor = CompactDoubleSpinBox()
                editor.setDecimals(0 if key.endswith(('_FRAMES', '_HITS', '_COUNT', '_BINS', '_SUPPORT')) else 4)
                editor.setRange(-1000000, 1000000)
                editor.setValue(value)
                signal = editor.valueChanged
            else:
                editor = QLineEdit(json.dumps(value))
                signal = editor.editingFinished
            set_help(editor, tip)
            editor.setObjectName(group + '.' + key)
            category = QTableWidgetItem(tr(kind))
            category.setFlags(category.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.table.setItem(row, 1, category)
            self.table.setCellWidget(row, 2, editor)
            self.editors[(group, key)] = (editor, value, row)
            signal.connect(self.persist_edits)
            if isinstance(value, bool):
                reference = QCheckBox()
                reference.toggled.connect(lambda checked, g=group, k=key: self.edit_reference(g, k, checked))
            else:
                reference = CompactDoubleSpinBox()
                reference.setDecimals(editor.decimals())
                reference.setRange(editor.minimum(), editor.maximum())
                reference.valueChanged.connect(lambda number, g=group, k=key: self.edit_reference(g, k, number))
            set_help(reference, help_message('inference_dialogs.reference'))
            if isinstance(value, bool):
                background = QWidget()
                background.setObjectName('referenceBackground')
                layout = QHBoxLayout(background)
                layout.setContentsMargins(0, 0, 0, 0)
                layout.addWidget(reference)
                self.table.setCellWidget(row, 3, background)
            else:
                self.table.setCellWidget(row, 3, reference)
            self.reference_editors[(group, key)] = reference
            label.tip = tip
        protect_inputs(self.table, value_tips=True)
        self.bind_rows()
        self.render_scheme()
        schedule_configured_table_sort(self.table)

    def bind_rows(self):
        # Qt owns the items. Refresh the translation locations and editor row references after sorting.
        for row in range(self.table.rowCount()):
            label = self.table.item(row, 0)
            editor, original, _ = self.editors[label.key]
            self.editors[label.key] = (editor, original, row)
            bind_item_text(label, 'text', tr(label.key[1].replace('_', ' ').title()))
            bind_item_text(self.table.item(row, 1), 'text', tr(label.kind))
            set_help(label, label.tip)

    def sort_parameters(self, column, order):
        for key, (editor, original, row) in self.editors.items():
            label = self.table.item(row, 0)
            if column in (2, 3):
                value = editor if column == 2 else self.reference_editors[key]
                label.sort_key = value.isChecked() if isinstance(original, bool) else value.value()
            elif column == 4:
                actual = self.table.item(row, 4).data(Qt.UserRole)
                label.sort_key = (actual is None, actual or 0)
            else:
                label.sort_key = self.table.item(row, column).text().casefold()
        self.table.showRow(self.editors['modules', 'pose_two_arenas'][2])
        self.table.sortItems(0, order)
        self.bind_rows()
        self.update_arena_row()

    def effective_config(self):
        from inference.inference_config import load_config
        result = copy.deepcopy(self.base_config)
        result['confidence_policy'] = 'dual_stream_v1'
        for (group, key), (editor, original, _row) in self.editors.items():
            if isinstance(original, bool):
                value = editor.isChecked()
            elif isinstance(original, int):
                value = int(editor.value()) if editor.decimals() == 0 else editor.value()
            elif isinstance(original, float):
                value = editor.value()
            else:
                value = json.loads(editor.text())
            result[group][key] = value
        return load_config(result['preset'], result)

    def persist_edits(self, *_):
        try:
            self.controller.draft_config = self.effective_config()
            self.controller.sync_confidence_controls(self.controller.draft_config)
            self.lab.config_changed()
            self.render_scheme()
        except (ValueError, TypeError, KeyError) as exc:
            self.lab.cancel()
            self.render_scheme()
            self.info.setText(tr("Invalid draft: ") + tr(str(exc)))

    def update_arena_row(self):
        key = 'pose_two_arenas'
        editor, original, row = self.editors['modules', key]
        # Keep both sides of the comparison visible when switching away from a dual arena project.
        names = {self.base_config['preset'], self.scheme['preset']}
        declared = any(name in names and data.get('modules', {}).get(key) for _, name, _, data in self.presets)
        self.table.setRowHidden(row, not (declared or original or editor.isChecked() or self.scheme['modules'].get(key)))

    def render_scheme(self):
        self.update_arena_row()
        part = self.lab.source.segment(self.controller.main.current_frame) if self.lab.active() else None
        reader = self.lab.source.readers.get(part[2]) if part else None
        showing = reader.result.get('config', {}) if reader else {}
        for (group, key), (_editor, _original, row) in self.editors.items():
            value = self.scheme.get(group, {}).get(key)
            current = _editor.isChecked() if isinstance(_original, bool) else _editor.value()
            reference = self.reference_editors[(group, key)]
            reference.blockSignals(True)
            reference.setChecked(bool(value)) if isinstance(value, bool) else reference.setValue(float(value or 0))
            reference.blockSignals(False)
            if isinstance(value, bool):
                # Style only the cell container; leave native checkbox indicators intact.
                self.table.cellWidget(row, 3).setStyleSheet(
                    'QWidget#referenceBackground { background-color: #ffefaa; }'
                    if current != value else '')
            else:
                reference.setStyleSheet('background-color: #ffefaa;' if current != value else '')
            actual = showing.get(group, {}).get(key)
            text = ('√' if actual else '') if isinstance(actual, bool) else (format(actual, '.15g') if isinstance(actual, (int, float)) else '—')
            item = QTableWidgetItem(text)
            item.setData(Qt.UserRole, actual)
            item.setToolTip(tr(text or '--'))
            item.setFlags(Qt.ItemFlag.ItemIsEnabled)
            if actual is not None and current != actual:
                item.setBackground(QColor(255, 215, 215))
            self.table.setItem(row, 4, item)

    def edit_reference(self, group, key, value):
        self.scheme[group][key] = value
        self.render_scheme()

    def rebuild_schemes(self):
        old = self.scheme_combo.currentData()
        self.scheme_combo.blockSignals(True)
        self.scheme_combo.clear()
        for label, name, _path, _value in self.presets:
            self.scheme_combo.add_translated_item(tr(label), name)
        for index, _result in enumerate(self.lab.trials):
            self.scheme_combo.add_translated_item(tr("Trial {v0}", v0=index+1), ('trial', index))
        selected = self.scheme_combo.findData(old)
        if selected < 0:
            selected = self.scheme_combo.findData(self.base_config['preset'])
        self.scheme_combo.setCurrentIndex(max(0, selected))
        self.scheme_combo.blockSignals(False)
        self.compare_scheme()

    def compare_scheme(self, *_):
        from inference.inference_config import load_config
        value = self.scheme_combo.currentData()
        if isinstance(value, (tuple, list)):
            self.scheme = copy.deepcopy(self.lab.trials[int(value[1])]['config'])
        elif value:
            self.scheme = load_config(value)
        self.render_scheme()

    def use_scheme(self):
        from inference.inference_config import load_config
        try:
            self.scheme = load_config(overrides=self.scheme)
        except ValueError as exc:
            QMessageBox.warning(self, tr('Invalid reference'), tr(str(exc)))
            return
        self.controller.draft_config = copy.deepcopy(self.scheme)
        self.populate(self.scheme)
        self.persist_edits()

    def save_as(self):
        try:
            config = self.effective_config()
            path, _ = QFileDialog.getSaveFileName(self, tr('Save settings snapshot'), '', tr('JSON (*.json)'))
            if path:
                Path(path).write_text(json.dumps(config, indent=2, ensure_ascii=False), encoding='utf-8')
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, tr('Settings'), tr(str(exc)))

    def load_preset(self):
        from inference.inference_config import load_config
        path, _ = get_open_file_name(self, tr('Open settings snapshot'), '', 'JSON (*.json)')
        if path:
            try:
                values = json.loads(Path(path).read_text(encoding='utf-8-sig'))
                if not isinstance(values, dict) or not values:
                    raise ValueError("Expected a settings snapshot")
                self.scheme = load_config(overrides=values)
                self.use_scheme()
            except (OSError, ValueError, TypeError, RecursionError, OverflowError) as exc:
                from app.config_issues import report
                report(path, exc)
                QMessageBox.warning(self, tr('Settings'), f"{path}\n{exc}")

    def interval_changed(self, *_):
        self.lab.before_seconds, self.lab.after_seconds = self.before_spin.value(), self.after_spin.value()

    def center_here(self):
        self.lab.anchor_frame = int(self.controller.main.current_frame)
        self.interval_changed()
        self.lab.update_interval()
        self.lab.set_option('enabled', True, persist=False)
        self.lab.view = 'Mixed'
        self.run_lab('local')

    def select_view(self, index):
        value = self.view_combo.itemData(index)
        self.lab.select_view(value)
        if value and value.startswith('T'):
            self.scheme_combo.setCurrentIndex(self.scheme_combo.findData(('trial', int(value[1:]))))
            self.compare_scheme()

    def run_lab(self, mode):
        try:
            self.controller.draft_config = self.effective_config()
        except (ValueError, TypeError, KeyError) as exc:
            QMessageBox.warning(self, tr("Invalid settings"), tr(str(exc)))
            return
        self.lab.set_option('enabled', True, persist=False)
        self.lab.view = 'Mixed'
        self.lab.update(mode)

    def refresh_state(self):
        if self._finished:
            return
        self.loop_check.blockSignals(True)
        self.loop_check.setChecked(self.lab.loop)
        self.loop_check.blockSignals(False)
        self.view_combo.blockSignals(True)
        self.view_combo.clear()
        for label, value in [('Mixed', 'Mixed'), ('Changes','Changes'), *[(tr('Trial {v0}', v0=i+1), f'T{i}') for i in range(len(self.lab.trials))],
                             ('Raw', 'Raw'), ('Off', 'Off')]:
            self.view_combo.add_translated_item(tr(label), value)
        self.view_combo.setCurrentIndex(max(0, self.view_combo.findData(self.lab.view if self.lab.enabled else 'Off')))
        self.view_combo.blockSignals(False)
        if self.scheme_combo.count() != len(self.presets) + len(self.lab.trials):
            self.rebuild_schemes()
        self.keep_btn.setEnabled(self.lab.b is not None and not self.lab.stale and self.lab.active_id is None)
        self.update_btn.setEnabled(bool(self.controller.raw_cache))
        for button in (self.raw_btn,self.changes_btn):
            button.setEnabled(self.lab.active())
        self.save_preview_btn.setEnabled(self.lab.active() and self.lab.active_id is None)
        self.apply_raw_btn.setEnabled(self.lab.active() and self.lab.active_id is None)
        self.reprocess_btn.setEnabled(self.lab.active() and bool(self.lab.source.edits.dirty_frames) and self.lab.active_id is None)
        self.load_btn.setEnabled(self.controller.result_path is not None)
        self.info.setText(tr('Anchor {v0} · Frames {v1}–{v2} · ', v0=(self.lab.anchor_frame), v1=(self.lab.start), v2=(self.lab.end)) + tr(self.lab.status))
        self.info.setToolTip(tr(self.info.text()))
        self.render_scheme()

    def use_settings(self):
        try:
            config = self.effective_config()
        except (ValueError, TypeError, KeyError) as exc:
            QMessageBox.warning(self, tr("Invalid settings"), tr(str(exc)))
            return
        self._finished = True
        self.controller.draft_config = None
        self.controller.set_config(config)
        settings = self.controller.main.settings
        for name in ('before_seconds', 'after_seconds', 'enabled'):
            settings.setValue('inference/lab/' + name, getattr(self.lab, name))
        settings.setValue('inference/lab/view', self.lab.view if self.lab.view in ('Raw', 'Mixed', 'Changes') else 'Mixed')
        settings.remove('inference/lab/loop')
        settings.sync()
        self.accept()

    def load_result(self):
        self.use_settings()
        if self._finished:
            self.controller.load_result()

    def reject(self):
        if not self._finished:
            self._finished = True
            self.lab.cancel()
            self.controller.draft_config = None
            same_binding = self.opening_binding == (self.controller.raw_cache, self.controller.raw_video)
            if same_binding:
                completed = self.lab.b
                completed_view = self.lab.view
                for name in ('start','end','anchor_frame','before_seconds','after_seconds'):
                    setattr(self.lab, name, self.opening[name])
                if completed is not None and completed is not self.opening_readers[1]:
                    # Parameter cancellation never restores obsolete source identities.
                    self.lab.b = completed
                    self.lab.enabled = True
                    self.lab.view = completed_view if completed_view in ('Raw', 'Mixed', 'Changes') else 'Mixed'
                    self.lab.stale = True
                    self.lab.status = 'Completed preview retained; parameter edits discarded.'
                self.controller.main._raw_preview_cache = self.opening_raw
            else:
                self.lab.cache_changed()
            settings = self.controller.main.settings
            self.controller.sync_confidence_controls()
            floor = self.controller.main.inference_yolo_conf
            floor.blockSignals(True)
            floor.setValue(self.opening_conf_value)
            floor.blockSignals(False)
            if self.opening_conf_floor is None:
                settings.remove('inference/yolo_conf')
            else:
                settings.setValue('inference/yolo_conf', self.opening_conf_floor)
            if same_binding:
                settings.remove('inference/lab')
                for key, value in self.opening_lab_settings.items():
                    settings.setValue(key, value)
                if self.opening_view_setting is None:
                    settings.remove('inference/lab/view')
                else:
                    settings.setValue('inference/lab/view', self.opening_view_setting)
            settings.sync()
            self.lab.refresh()
        super().reject()


def sleap_pack_error(stdout, stderr):
    for line in reversed(stdout.splitlines()):
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get('error'):
            return str(event['error'])
    return (stderr.strip() or stdout.strip())[-500:]


def pack_sleap_selection(window, parent, button, report, path, partner=None, selected=None):
    from ui.reviewer_workflows import job_start, job_end
    dst, _ = QFileDialog.getSaveFileName(parent, tr('Save pose model'),
        str(path.with_suffix('.arpose')), 'Reviewer (*.arpose)')
    if not dst:
        return
    if Path(dst).exists():
        report(tr('Choose a new filename.'))
        return

    try:
        program, args = window.inference_worker_command()
    except ValueError as exc:
        report(str(exc))
        return
    proc = QProcess(window)
    job = job_start(window, 'pack_sleap', proc.kill, dst)
    button.setEnabled(False)
    report(tr('Packing model…'))

    def finish(code):
        from shiboken6 import isValid
        success = code == 0 and Path(dst).is_file()
        status = 'completed' if success else 'cancelled' if job.get('status') == 'cancel_requested' else 'failed'
        error = sleap_pack_error(bytes(proc.readAllStandardOutput()).decode('utf8', 'replace'),
                                 bytes(proc.readAllStandardError()).decode('utf8', 'replace'))
        job_end(window, job, status, None if success else error)
        if isValid(button):
            button.setEnabled(True)
            if not success or not selected:
                report(dst if success else error or proc.errorString())
        if success and selected:
            selected(dst)
        proc.deleteLater()
    proc.errorOccurred.connect(lambda error: finish(1) if error == QProcess.FailedToStart else None)
    proc.finished.connect(finish)
    proc.start(program, [*args, '--model', str(path), *(['--sleap-partner', str(partner)] if partner else []), '--pack-sleap', dst])
