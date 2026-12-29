"""Modeless batch queue sharing the same PTS cache and jobs as the player."""
from __future__ import annotations
from concurrent.futures import Future
from pathlib import Path
import json
import subprocess
import threading

from PySide6.QtCore import QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QFileDialog, QVBoxLayout, QHBoxLayout, QAbstractItemView, QHeaderView
from ui.widgets import QCheckBox, QDialog, QPushButton, QLabel, QLineEdit, QTableWidget
from PySide6.QtWidgets import QTableWidgetItem
from app.i18n import tr
from core.reviewer_core import VIDEO_EXTENSIONS
from media.decoding import resolve_ffmpeg_executable, resolve_ffprobe_executable, hidden_subprocess_kwargs
from media.video_pts_index import request_video_pts_index, cancel_video_pts_index, release_background_index, sidecar_index_path, _run_probe, _cache_root, _cache_path, _source_signature
from ui.reviewer_workflows import job_start, job_end


class VideoIndexDialog(QDialog):
    def __init__(self, main):
        super().__init__(main)
        self.main = main
        self.setWindowTitle(tr("Video indexes"))
        self.resize(980, 520)
        self.jobs = []
        self.active = None
        self.running = False
        layout = QVBoxLayout(self)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels([tr("Video"), tr("Status"), tr("Progress"), tr("Frames"), tr("Cache MiB")])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        layout.addWidget(self.table, 1)
        row = QHBoxLayout()
        self.add_btn = QPushButton(tr("Add videos"))
        self.folder_btn = QPushButton(tr("Add folder"))
        self.remove_btn = QPushButton(tr("Remove"))
        self.start_btn = QPushButton(tr("Start"))
        self.cancel_btn = QPushButton(tr("Cancel current"))
        self.open_btn = QPushButton(tr("Open cache folder"))
        self.close_btn = QPushButton(tr("Close"))
        row.addWidget(self.add_btn)
        row.addWidget(self.folder_btn)
        row.addWidget(self.remove_btn)
        row.addStretch()
        row.addWidget(self.start_btn)
        row.addWidget(self.cancel_btn)
        row.addWidget(self.close_btn)
        layout.addLayout(row)
        cache_row = QHBoxLayout()
        self.cache_edit = QLineEdit(str(_cache_root()))
        browse = QPushButton(tr("Browse"))
        cache_row.addWidget(QLabel(tr("PTS cache:")))
        cache_row.addWidget(self.cache_edit, 1)
        cache_row.addWidget(browse)
        cache_row.addWidget(self.open_btn)
        self.beside = QCheckBox(tr("Beside each video"))
        cache_row.addWidget(self.beside)
        for control in (self.cache_edit, browse, self.open_btn):
            self.beside.toggled.connect(control.setDisabled)
        layout.addLayout(cache_row)
        self.info = QLabel(tr("Videos run in sequence. Index workers controls segments within each video; Auto adapts to RAM and measured throughput. Cached indexes are reused."))
        self.info.setWordWrap(True)
        layout.addWidget(self.info)
        self.add_btn.clicked.connect(self.choose_files)
        self.folder_btn.clicked.connect(self.choose_folder)
        self.remove_btn.clicked.connect(self.remove)
        self.start_btn.clicked.connect(self.start)
        self.cancel_btn.clicked.connect(self.cancel_current)
        self.close_btn.clicked.connect(self.close)
        browse.clicked.connect(self.browse_cache)
        self.open_btn.clicked.connect(lambda:QDesktopServices.openUrl(QUrl.fromLocalFile(self.cache_edit.text())))
        self.timer = QTimer(self)
        self.timer.setInterval(300)
        self.timer.timeout.connect(self.poll)
        main.destroyed.connect(self.shutdown)

    def add_paths(self, paths, sources=None):
        existing = {str(Path(j["path"]).resolve()).casefold() for j in self.jobs}
        for value in paths:
            path = Path(value)
            if path.suffix.lower() not in VIDEO_EXTENSIONS or str(path.resolve()).casefold() in existing:
                continue
            existing.add(str(path.resolve()).casefold())
            self.jobs.append(dict(path=str(path), bout=(sources or {}).get(str(path)), status="pending", frames=0, total=0, cancel=threading.Event()))
        self.refresh()

    def choose_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, tr("Add videos"), "", "Videos ("+" ".join("*"+e for e in VIDEO_EXTENSIONS)+")")
        self.add_paths(paths)

    def choose_folder(self):
        folder = QFileDialog.getExistingDirectory(self, tr("Add folder"))
        if folder:
            self.add_paths(sorted(str(p) for p in Path(folder).iterdir() if p.is_file()))

    def browse_cache(self):
        folder = QFileDialog.getExistingDirectory(self, tr("PTS cache"), self.cache_edit.text())
        if folder:
            self.cache_edit.setText(folder)

    def remove(self):
        for row in sorted({i.row() for i in self.table.selectionModel().selectedRows()}, reverse=True):
            if self.jobs[row] is self.active:
                continue
            self.jobs.pop(row)
        self.refresh()

    def start(self):
        if not self.running:
            if not self.beside.isChecked():
                root = Path(self.cache_edit.text()).expanduser()
                try:
                    root.mkdir(parents=True, exist_ok=True)
                except OSError as exc:
                    self.info.setText(str(exc))
                    return
                self.main.settings.setValue("paths/pts_cache_dir", str(root))
                self.main.settings.sync()
            for job in self.jobs:
                if job["status"] in ("cancelled", "error"):
                    job.update(status="pending", cancel=threading.Event())
            self.task = job_start(self.main,"indexes",self.cancel_current)
            self.running = True
            self.timer.start()
            self.poll()

    def launch(self, job):
        ffmpeg = resolve_ffmpeg_executable(self.main.decoder_ffmpeg_edit.text())
        ffprobe = resolve_ffprobe_executable(self.main.decoder_ffprobe_edit.text(), ffmpeg or "ffmpeg")
        output_beside = self.beside.isChecked()
        workers = self.main.decoder_index_workers_spin.value()
        threads = self.main.decoder_threads_spin.value()
        hw = self.main.decoder_hwaccel_combo.currentText()
        prepared = Future()
        prepared.cancel_requested = job['cancel']
        prepared.index_process = None
        prepared.index_processes = set()
        cancelled = job['cancel']
        job['prepare'] = prepared
        def prepare():
            run = _run_probe([ffprobe or "ffprobe", "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream=avg_frame_rate,nb_frames,duration:format=duration", "-of", "json", job["path"]],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", timeout=20,
                job=prepared, **hidden_subprocess_kwargs())
            if run.returncode:
                raise RuntimeError(run.stderr.strip())
            info = json.loads(run.stdout)
            stream = info["streams"][0]
            num, den = str(stream.get("avg_frame_rate", "25/1")).split("/")
            fps = float(num)/float(den) if float(den) else 25.
            if cancelled.is_set():
                raise InterruptedError()
            job["total"] = int(stream["nb_frames"]) if str(stream.get("nb_frames","")).isdigit() else round(
                float(stream.get("duration", info.get("format",{}).get("duration",0)))*fps)
            if cancelled.is_set():
                raise InterruptedError()
            job["cache"] = (sidecar_index_path(job["path"]) if output_beside
                            else _cache_path(_source_signature(Path(job["path"]), 0)))
            future = request_video_pts_index(job["path"], ffprobe_path=ffprobe, nominal_fps=fps,
                expected_frames=job["total"], ffmpeg_path=ffmpeg, hwaccel=hw, threads=threads, workers=workers, background=True, index_path=job["cache"])
            if job.get('prepare') is prepared:
                job["index"] = future
            if cancelled.is_set() and not future.foreground_requested:
                cancel_video_pts_index(future)
                future.add_done_callback(release_background_index)
            return future
        def run():
            try:
                prepared.set_result(prepare())
            except Exception as exc:
                prepared.set_exception(exc)
        threading.Thread(target=run, daemon=True, name='index-queue-probe').start()

    def reject(self):
        if self.running:
            self.cancel_current()
            return
        super().reject()

    def cancel_current(self):
        if self.running:
            job_end(self.main,self.task,"cancelled")
        self.running = False
        job = self.active
        if job is None:
            return
        job["cancel"].set()
        future = job.get("index")
        if future is not None and not future.foreground_requested:
            cancel_video_pts_index(future)
            future.add_done_callback(release_background_index)
        job["status"] = "cancelled"
        prepared = job.get('prepare')
        def forget(_done):
            if job.get('prepare') is prepared:
                job.pop('index', None)
                job.pop('prepare', None)
        if prepared is not None:
            cancel_video_pts_index(prepared)
            prepared.add_done_callback(forget)
        # A shared foreground index continues; only this queue stops waiting.
        self.active = None
        self.refresh()

    def poll(self):
        job = self.active
        if job is not None:
            try:
                prepared = job["prepare"]
                if prepared.done():
                    future = prepared.result()
                    data = future.progress
                    job.update(status=data["stage"], frames=data.get("frames",0))
                    if future.done():
                        result = future.result()
                        job.update(status="ready", frames=result.frame_count, total=result.frame_count)
                        cache = job["cache"]
                        if job.get("bout"):
                            from app.bout_batch import record_result
                            record_result(job["bout"], 'pts_index_file', cache)
                        job["bytes"] = cache.stat().st_size if cache.exists() else 0
                        release_background_index(future)
                        job.pop("index", None)
                        job.pop("prepare", None)
                        self.active = None
            except Exception as exc:
                job.update(status="error", error=str(exc))
                job.pop("index", None)
                job.pop("prepare", None)
                self.active = None
        if self.running and self.task:
            self.task.update(progress=sum(j["status"] in ("ready","error") for j in self.jobs),
                             total=len(self.jobs))
        if self.active is None and self.running:
            job = next((j for j in self.jobs if j["status"] == "pending"), None)
            if job:
                self.active = job
                job["status"] = "probing"
                self.launch(job)
            else:
                self.running = False
                errors = sum(j["status"]=="error" for j in self.jobs)
                job_end(self.main,self.task,"failed" if errors else "completed")
        self.beside.setEnabled(not self.running)
        self.cache_edit.setEnabled(not self.running and not self.beside.isChecked())
        if not self.running and self.active is None:
            self.timer.stop()
        self.refresh()

    def refresh(self):
        self.table.setRowCount(len(self.jobs))
        for row, job in enumerate(self.jobs):
            total = job["total"]
            progress = f"{min(100,job['frames']*100/total):.1f}%" if total else "—"
            values = (job["path"], tr(job["status"]), progress, str(job["frames"]),
                      f"{job['bytes']/(1<<20):.2f}" if "bytes" in job else "—")
            for col, value in enumerate(values):
                item = self.table.item(row,col)
                if item is None:
                    item = QTableWidgetItem()
                    self.table.setItem(row,col,item)
                item.setText(value)
                item.setToolTip(job.get("error", value))
        self.start_btn.setEnabled(not self.running)
        self.cancel_btn.setEnabled(self.active is not None)

    def shutdown(self):
        self.cancel_current()
        self.timer.stop()
