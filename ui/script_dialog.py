"""Export an isolated analysis bundle without saving the live project."""
import hashlib
from pathlib import Path
import re

from PySide6.QtCore import Qt, QThread, QTimer
from PySide6.QtWidgets import QFileDialog, QFormLayout, QGridLayout, QHBoxLayout, QTabWidget, QVBoxLayout, QWidget
from app.i18n import tr
from core.reviewer_core import parse_frame_ranges, ranges_to_text
from core.script_bundle import DEFAULT_OUTPUTS
from ui.help_text import install_dialog_help
from ui.script_replay import ReplayPanel, admission_text
from ui.path_links import FilePath, FileReceipt
from ui.widgets import QCheckBox, QComboBox, QDialog, QLabel, QLineEdit, QPushButton


def suggested_folder(path):
    root = Path(path)
    candidate = root
    index = 1
    while candidate.exists():
        index += 1
        candidate = root.with_name(f'{root.stem}_{index}.zip' if root.suffix.lower()=='.zip' else f'{root.name}_{index}')
    return candidate


class ScriptWorker(QThread):
    def __init__(self, parent, snapshot, path, options):
        super().__init__(parent)
        self.snapshot, self.path, self.options = snapshot, path, options
        self.report, self.error, self.cancelled = None, '', False

    def check(self):
        if self.isInterruptionRequested():
            raise InterruptedError()

    def run(self):
        try:
            if 'inference' in self.options:
                model, recipe = self.options['inference']
                if model.is_file():
                    sha = hashlib.sha256()
                    with model.open('rb') as stream:
                        for part in iter(lambda: stream.read(1024 * 1024), b''):
                            self.check()
                            sha.update(part)
                    recipe['sha256'] = sha.hexdigest()
                self.options['inference'] = recipe
            self.report = self.snapshot.export(self.path, check=self.check, **self.options)
        except InterruptedError:
            self.cancelled = True
        except Exception as exc:
            self.error = str(exc) or type(exc).__name__
        finally:
            self.snapshot = None


def show_script_dialog(window):
    if window.script_dialog is not None:
        window.script_dialog.raise_()
        return window.script_dialog
    dialog = ScriptDialog(window)
    window.script_dialog = dialog
    dialog.finished.connect(lambda _: setattr(window, 'script_dialog', None))
    dialog.show()
    return dialog


class ScriptDialog(QDialog):
    def __init__(self, window):
        super().__init__(None, Qt.Window | Qt.WindowTitleHint | Qt.WindowSystemMenuHint |
                         Qt.WindowMinMaxButtonsHint | Qt.WindowCloseButtonHint)
        if hasattr(window,'windowIcon'):
            self.setWindowIcon(window.windowIcon())
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle(tr('Export reproducible analysis'))
        self.main = window
        self.worker = None
        session = window.session
        project = session.last_saved_path or session.annotation_path or session.video_path or Path.home() / 'annotations'
        dest = Path(project).absolute()
        outer = QVBoxLayout(self)
        self.form = QWidget()
        self.tabs = QTabWidget()
        outer.addWidget(self.tabs)
        self.tabs.addTab(self.form, tr('Export'))
        self.replay = ReplayPanel(self)
        self.tabs.addTab(self.replay, tr('Import and replay'))
        layout = QVBoxLayout(self.form)
        layout.setContentsMargins(0, 0, 0, 0)
        self.options = QFormLayout()
        layout.addLayout(self.options)
        line = QHBoxLayout()
        self.destination = FilePath(str(suggested_folder(dest.with_name(dest.stem + '_script.zip'))))
        line.addWidget(self.destination)
        self.browse_destination = browse = QPushButton(tr('Browse'))
        browse.clicked.connect(self._browse)
        line.addWidget(browse)
        self.options.addRow(QLabel(tr('New ZIP or folder:')), line)
        self.mode = QComboBox()
        self.mode.addItems(['Reviewed annotations', 'Replay edit commands', 'Replay saved changes'])
        self.options.addRow(QLabel(tr('Starting point:')), self.mode)
        self.interpolation = QComboBox()
        self.interpolation.addItems(['Automatic (edit date)', 'Legacy (keep inactive rows)', 'Current (fill inactive gaps)'])
        self.options.addRow(QLabel(tr('Interpolation:')), self.interpolation)
        self.hint = QLabel()
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        self.mode.currentIndexChanged.connect(self._describe)
        self._describe()
        self.ranges = QLineEdit(ranges_to_text(session.analysis_ranges() or [(1, session.max_frame)]))
        self.options.addRow(QLabel(tr('Source frames:')), self.ranges)
        self.ids = QLineEdit()
        self.ids.setPlaceholderText(tr('All IDs, or enter IDs separated by commas'))
        choose = QPushButton(tr('Use selection'))
        self.choose_selected = choose
        choose.clicked.connect(lambda: self.ids.setText(','.join(map(str, sorted(window.selected_track_ids)))))
        line = QHBoxLayout()
        line.addWidget(self.ids)
        line.addWidget(choose)
        self.options.addRow(QLabel(tr('Track IDs:')), line)
        self.classes = QLineEdit()
        self.classes.setPlaceholderText(tr('All classes, or enter names separated by commas'))
        self.options.addRow(QLabel(tr('Classes:')), self.classes)
        labels = dict(trajectories=tr('Trajectory table'), summary=tr('Individual summary'),
                      paths=tr('Trajectory plot'), speeds=tr('Speed plot if time is verified'),
                      events=tr('Event intervals'), distances=tr('Pairwise distances (large)'))
        grid = QGridLayout()
        layout.addLayout(grid)
        self.outputs = {}
        for i, (key, label) in enumerate(labels.items()):
            option = QCheckBox(label)
            option.setChecked(key in DEFAULT_OUTPUTS)
            self.outputs[key] = option
            grid.addWidget(option, i // 2, i % 2)
        self.reference = QCheckBox(tr('Generate reference results for verification'))
        self.reference.setChecked(True)
        layout.addWidget(self.reference)
        self.extrapolated = QCheckBox(tr('Include extrapolated positions'))
        layout.addWidget(self.extrapolated)
        self.timing = QLineEdit()
        self.timing.setPlaceholderText(tr('Optional evidence for original experimental time'))
        self.rate = QLineEdit()
        self.rate.setPlaceholderText(tr('Confirmed CFR only (fps)'))
        self.rate.setMaximumWidth(200)
        clock = QHBoxLayout()
        clock.addWidget(self.rate)
        clock.addWidget(self.timing)
        layout.addLayout(clock)
        self.include_recipe = QCheckBox(tr('Include current inference settings and model fingerprint'))
        layout.addWidget(self.include_recipe)
        layout = outer
        self.status = FileReceipt(tr('Current Scale, Camera and timing settings are included. The original video stays here.'))
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.status)
        buttons = QHBoxLayout()
        buttons.addStretch()
        self.export_btn = QPushButton(tr('Export'))
        self.export_btn.setDefault(True)
        self.export_btn.clicked.connect(self._start)
        buttons.addWidget(self.export_btn)
        self.cancel_btn = QPushButton(tr('Cancel'))
        self.cancel_btn.clicked.connect(self.reject)
        buttons.addWidget(self.cancel_btn)
        layout.addLayout(buttons)
        self.tabs.currentChanged.connect(self._tab_changed)
        self.tabs.setCurrentIndex(1 if session.working_df.empty else 0)
        self._session = session
        self._project = project
        self._watch = QTimer(self, interval=350)
        self._watch.timeout.connect(self._refresh_export)
        self._watch.start()
        self._refresh_export()
        install_dialog_help(self)
        self.resize(600, self.sizeHint().height())
        if self.tabs.currentIndex():
            self._fit_replay()

    def _refresh_export(self):
        if self.worker:
            return
        session = self.main.session
        project = session.last_saved_path or session.annotation_path or session.video_path or Path.home() / 'annotations'
        if session is not self._session or project != self._project:
            self._session, self._project = session, project
            dest = Path(project).absolute()
            self.destination.setText(str(suggested_folder(dest.with_name(dest.stem + '_script.zip'))))
            self.ranges.setText(ranges_to_text(session.analysis_ranges() or [(1, session.max_frame)]))
            self.ids.clear()
            self.classes.clear()
        self.choose_selected.setEnabled(bool(self.main.selected_track_ids))
        enabled = not session.working_df.empty
        self.form.setEnabled(enabled)
        self.export_btn.setEnabled(enabled)

    def _tab_changed(self, index):
        self.export_btn.setVisible(index == 0)
        self.cancel_btn.setText(tr('Close') if index else tr('Cancel'))
        self.replay.stop()
        self.status.clear()
        if index:
            self._fit_replay()

    def _fit_replay(self):
        screen = self.screen().availableGeometry()
        self.resize(max(self.width(), min(960, screen.width()-60)),
                    max(self.height(), min(620, screen.height()-100)))

    def _describe(self):
        self.options.setRowVisible(self.interpolation, self.mode.currentIndex() == 1)
        if self.mode.currentIndex() == 2:
            self.hint.setText(tr('Check changes between SQLite saves. Unsaved edits enter the analysis only. Earlier positions may be included.'))
        elif self.mode.currentIndex() == 1:
            self.hint.setText(tr('Replay recorded box, keypoint and ID edits. Missing steps are reported.'))
        else:
            self.hint.setText(tr('Uses current annotations, including unsaved edits. Finish any active tool first.'))

    def _browse(self):
        path = Path(self.destination.text())
        name, _ = QFileDialog.getSaveFileName(self, tr('Export'), str(path), 'ZIP (*.zip)')
        if name:
            self.destination.setText(str(suggested_folder(Path(name))))

    def _start(self):
        if self.worker is not None:
            return
        if self.main.session is not self._session or self.main.session.working_df.empty:
            self._refresh_export()
            return
        def items(text):
            return [s.strip() for s in re.split('[,，]', text) if s.strip()]
        try:
            path = Path(self.destination.text().strip()).expanduser()
            if not path.is_absolute() or path.exists():
                raise ValueError(tr('Choose a new ZIP or folder with an absolute path.'))
            w = self.main
            text = self.ranges.text().strip()
            if not re.fullmatch(r'\d+(?:\s*-\s*\d+)?(?:\s*[,，]\s*\d+(?:\s*-\s*\d+)?)*', text) or any(
                    not 1 <= int(n) <= w.session.max_frame for n in re.findall(r'\d+', text)):
                raise ValueError(tr('Enter valid source frames, for example 1-50,75-100.'))
            ranges = parse_frame_ranges(text, min_frame=1, max_frame=w.session.max_frame)
            enabled = [key for key, option in self.outputs.items() if option.isChecked()]
            if not enabled:
                raise ValueError(tr('Select at least one output.'))
            mode = ('reviewed', 'history', 'saves')[self.mode.currentIndex()]
            options = dict(mode=mode, ranges=ranges, outputs=enabled,
                           interpolation=('auto', 'legacy', 'current')[self.interpolation.currentIndex()],
                           track_ids=items(self.ids.text()), classes=items(self.classes.text()),
                           reference=self.reference.isChecked(), include_extrapolated=self.extrapolated.isChecked())
            options.update(confirmed_fps=float(self.rate.text()) if self.rate.text().strip() else None,
                           time_evidence=self.timing.text())
            if self.include_recipe.isChecked():
                from ui.reviewer_workflows import inference_recipe
                options['inference'] = inference_recipe(w)
            snapshot = w.reviewer_api.call('snapshot', history=mode == 'history')
        except Exception as exc:
            self.status.setText(tr('Export failed. {reason}', reason=tr(str(exc))))
            return
        self.worker = ScriptWorker(self, snapshot, path, options)
        self.worker.finished.connect(self._done)
        self._busy(True)
        self.status.setText(tr('Preparing the analysis package…'))
        from ui.reviewer_workflows import job_start
        self.worker.task = job_start(self.main, 'script', self.worker.requestInterruption, path)
        self.worker.start()

    def _busy(self, busy):
        self.tabs.setEnabled(not busy)
        self.export_btn.setEnabled(not busy and not self.main.session.working_df.empty)
        self.cancel_btn.setText(tr('Cancel') if busy or not self.tabs.currentIndex() else tr('Close'))

    def _done(self):
        job, self.worker = self.worker, None
        self._busy(False)
        from ui.reviewer_workflows import job_end
        job_end(self.main, job.task, 'cancelled' if job.cancelled else 'failed' if job.error else 'completed', job.error)
        job.deleteLater()
        if job.cancelled:
            self.status.setText(tr('Export cancelled.'))
        elif job.error:
            self.status.setText(tr('Export failed. {reason}', reason=tr(job.error)))
        else:
            message = tr('Package saved to {path}', path=str(job.path))
            if job.report:
                message += '\n' + admission_text(job.report) + ' ' + tr('Unit {unit}.', unit=job.report['unit'])
                if not job.report['valid']:
                    message += '\n' + tr('No positions admitted. Check the exclusions in quality.json.')
                if not job.report['time_verified']:
                    message += '\n' + tr('Time unverified. Speeds are unavailable.')
                if job.report.get('camera_origin') == 'reconstructed_from_anchors':
                    message += '\n' + tr('Camera motion reconstructed from saved anchors.')
                if job.report['skipped']:
                    message += '\n' + tr('Skipped plots are listed in quality.json.')
                if 'history' in job.report:
                    audit = job.report['history']
                    if audit['unavailable']:
                        message += '\n' + tr('Replay unavailable. See replay_report.json. Analysis uses current annotations.')
                    else:
                        message += '\n' + tr('Replayed {n} steps. Failed steps: {failed}.',
                                             n=audit['applied'], failed=audit['failed_steps'])
                        if audit['coverage'] == 'partial':
                            message += ' ' + tr('Partial history. See replay_report.json.')
                        elif audit['coverage'] == 'recorded_steps_with_warnings':
                            message += ' ' + tr('Save counts differ from journal counts. See replay_report.json.')
                        if audit.get('matches_saved'):
                            message += '\n' + tr('Matches the last save.')
                        if audit['matches_reviewed']:
                            message += '\n' + tr('Matches the reviewed boxes and analysis flags.')
                        else:
                            message += '\n' + tr('Compared with current annotations: {missing} missing, {extra} extra. See replay_differences.csv.',
                                                 missing=audit['missing'], extra=audit['extra'])
            self.status.show_paths(message,job.path)
            self.replay.path.setText(str(job.path))
            self.replay.baseline.clear()
            self.destination.setText(str(suggested_folder(job.path)))
            self.cancel_btn.setText(tr('Close'))

    def reject(self):
        if self.worker is not None:
            from PySide6.QtCore import QProcess
            if isinstance(self.worker, QProcess):
                self.worker.kill()
            else:
                self.worker.requestInterruption()
            self.status.setText(tr('Cancelling…'))
            return
        self.replay.stop()
        super().reject()
