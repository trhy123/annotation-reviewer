"""Per-video batch ROI assignments. Keep job identity independent of table sort order."""
import copy
from pathlib import Path
import sqlite3

from PySide6.QtWidgets import QFileDialog, QHBoxLayout

from app.i18n import tr
from core.inference_roi import load_roi
from media.analysis_clock import source_video_fingerprint
from ui.widgets import QComboBox, QLabel, QLineEdit, QPushButton


def install(dialog):
    row = QHBoxLayout()
    row.addWidget(QLabel(tr('ROI')))
    dialog.roi_mode = QComboBox()
    for label, key in [('Auto per video', 'auto'), ('ROI file or manifest', 'file'),
                       ('Use current template', 'template'), ('Fit two arenas', 'fit'), ('No ROI', 'off')]:
        dialog.roi_mode.add_translated_item(tr(label), key)
    dialog.roi_path = QLineEdit()
    dialog.roi_path.setPlaceholderText('*.roi.json / *.roi-batch.json / *.sqlite')
    dialog.roi_choose = QPushButton(tr('Choose'))
    dialog.roi_apply = QPushButton(tr('Apply to selected'))
    dialog.roi_apply.setToolTip(tr('Select rows first. Running jobs are unchanged.'))
    row.addWidget(dialog.roi_mode)
    row.addWidget(dialog.roi_path, 1)
    row.addWidget(dialog.roi_choose)
    row.addWidget(dialog.roi_apply)

    def choose():
        path, _ = QFileDialog.getOpenFileName(dialog, tr('Import ROI'), '', 'ROI (*.json *.sqlite)')
        if path:
            dialog.roi_path.setText(path)

    def controls():
        for control in (dialog.roi_path, dialog.roi_choose):
            control.setEnabled(dialog.roi_mode.currentData() == 'file')

    dialog.roi_mode.currentIndexChanged.connect(controls)
    dialog.roi_choose.clicked.connect(choose)
    dialog.roi_apply.clicked.connect(lambda: apply_selected(dialog))
    dialog.layout().insertLayout(1, row)
    controls()


def apply_selected(dialog):
    for index in dialog.selected_job_indices():
        if index not in dialog.active_processes.values():
            job = dialog.jobs[index]
            job['roi_mode'] = dialog.roi_mode.currentData()
            job['roi_path'] = dialog.roi_path.text().strip() if job['roi_mode'] == 'file' else ''
            resolve(dialog, job)
    dialog.refresh_table()


def resolve(dialog, job):
    """Do not silently substitute the full frame when an explicit region cannot be matched."""
    panel = getattr(dialog.main, 'region_panel', None)
    video = Path(job['video'])
    mode = job.get('roi_mode', 'auto')
    job.update(roi=None, roi_error='', roi_source='No ROI')
    try:
        if mode in ('fit', 'off'):
            job['roi_source'] = 'Fit two arenas' if mode == 'fit' else 'No ROI'
            return
        if mode == 'file':
            roi = load_roi(job['roi_path'], video)
            origin = 'File'
        elif mode == 'template':
            panel.refresh()
            roi = copy.deepcopy(panel.config)
            if not roi or not roi.get('enabled'):
                raise ValueError('Enable a template in Calibrate → ROI first.')
            roi['video'].update(name=video.name, video_sample_sha256=source_video_fingerprint(video))
            origin = 'Template'
        elif job.get('raw_cache'):
            from ui.inference_controller import cache_metadata, replay_roi
            metadata = cache_metadata(job['raw_cache'])
            roi = replay_roi(dialog.main, video, metadata)
            origin = 'Cache' if roi is metadata.get('inference_roi') else 'Auto'
        else:
            roi = panel.for_video(video) if panel is not None else None
            origin = 'Auto'
        if roi is not None:
            job.update(roi=roi, roi_source=origin)
    except (OSError, ValueError, TypeError, KeyError, IndexError, sqlite3.Error) as exc:
        job['roi_error'] = str(exc)


def summary(job):
    if job.get('roi_error'):
        return tr('Check ROI')
    roi = job.get('roi')
    source = tr(job.get('roi_source', 'Auto'))
    if not roi:
        return source
    if not roi.get('enabled'):
        return tr('No ROI')
    shapes = [s for s in roi['shapes'] if s.get('enabled', True)]
    count = sum(s['op'] == 'include' for s in shapes)
    return tr('{origin}  +{positive}  −{negative}', origin=source, positive=count, negative=len(shapes)-count)
