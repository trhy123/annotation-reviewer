"""Per-model point meanings. Read-only identifiers always address the original SQLite nodes."""
import json
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHeaderView, QHBoxLayout, QTableWidgetItem, QVBoxLayout

from app.i18n import tr
from core.pose import encode, validate_profiles
from ui.widgets import QLabel, QLineEdit, QDialog, QPushButton, QTableWidget


def model_id(metadata):
    raw = metadata.get('raw_metadata') or metadata
    model = (raw.get('provenance') or {}).get('model') or {}
    return raw.get('pose_model_id') or model.get('pose_model_id') or model.get('sha256')


def profile_key(metadata):
    key = model_id(metadata)
    if key:
        return 'pose_profiles/' + key
    # External annotations do not necessarily have a model fingerprint.
    source = metadata.get('pose_import') or (metadata.get('raw_metadata') or {}).get('pose_import')
    if source:
        from urllib.parse import quote
        return 'pose_profiles/imports/' + quote(str(source), safe='')
    return None


def separate_projects(project, metadata):
    # Save As can retain a common source fingerprint. Windows short paths may alias the same project.
    current, source = project.get('raw_cache'), metadata.get('raw_cache')
    return bool(current and source and current != source and Path(current).resolve() != Path(source).resolve())


def profiles_for(window, metadata):
    """Prefer the current project's assignments when replaying its own cache."""
    project = getattr(getattr(window, 'session', None), 'metadata', {})
    raw = project.get('raw_metadata') or {}
    if (raw.get('created_at') and raw.get('created_at') == metadata.get('created_at') and
            raw.get('video_fingerprint') == metadata.get('video_fingerprint') and model_id(raw) == model_id(metadata)
            and not separate_projects(project, metadata)):
        metadata = project
    if metadata.get('pose_profiles') is not None:
        return metadata['pose_profiles']
    key = profile_key(metadata)
    if key:
        saved = window.settings.value(key, '{}')
        try:
            return validate_profiles(json.loads(saved))
        except (ValueError, TypeError):
            return {}
    return {}


class PointNamesDialog(QDialog):
    def __init__(self, panel, names_by_class, *, model=False):
        super().__init__(panel.w)
        self.panel = panel
        self.model = model
        self.revision = panel.w.reviewer_api.revision()
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle(tr('Keypoint definitions'))
        metadata = panel.w.inference_ui.model_info if model else panel.w.session.metadata
        self.model_key = profile_key(metadata)
        self.original = profiles_for(panel.w, metadata)
        layout = QVBoxLayout(self)
        hint = QLabel(tr('Model keys stay unchanged. Use head, thorax and abdomen for the bumblebee preset, or name any other body parts. Display names can be in any language.'))
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels([tr('Model key'), tr('Role'), tr('Display name')])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.groups = {}
        for names in names_by_class.values():
            key = encode(list(names))
            if not names or key in self.groups:
                continue
            mapping = self.original.get(key, dict(roles=names, labels=names))
            fields = self.groups[key] = []
            for name, role, label in zip(names, mapping['roles'], mapping['labels']):
                row = self.table.rowCount()
                self.table.insertRow(row)
                item = QTableWidgetItem(name)
                item.setFlags(item.flags() & ~Qt.ItemIsEditable)
                item.setToolTip(name)
                self.table.setItem(row, 0, item)
                first, second = QLineEdit(role), QLineEdit(label if label != role else '')
                second.setPlaceholderText(role)
                first.textChanged.connect(second.setPlaceholderText)
                self.table.setCellWidget(row, 1, first)
                self.table.setCellWidget(row, 2, second)
                fields.append((name, first, second))
        layout.addWidget(self.table)
        scope = QLabel(tr('Applies to new runs of this model.') if model else
                       tr('Saves point definitions for this project and its source in settings.ini. Replay raw predictions to recalculate filters and checks.') if self.model_key else
                       tr('Updates this project. Replay raw predictions to recalculate filters and checks.'))
        scope.setWordWrap(True)
        layout.addWidget(scope)
        self.error = QLabel()
        self.error.setWordWrap(True)
        layout.addWidget(self.error)
        self.reset = QPushButton(tr('Model defaults'))
        self.save = QPushButton(tr('Apply'))
        self.cancel = QPushButton(tr('Cancel'))
        self.reset.clicked.connect(self.defaults)
        self.save.clicked.connect(self.apply)
        self.cancel.clicked.connect(self.reject)
        actions = QHBoxLayout()
        actions.addWidget(self.reset)
        actions.addStretch()
        actions.addWidget(self.cancel)
        actions.addWidget(self.save)
        layout.addLayout(actions)
        self.resize(545, min(600, 205 + self.table.rowCount()*34))

    def defaults(self):
        for group in self.groups.values():
            for name, role, label in group:
                role.setText(name)
                label.clear()

    def apply(self):
        w = self.panel.w
        mapping = dict(self.original)
        for key, group in self.groups.items():
            roles = [role.text().strip() for _, role, _ in group]
            labels = [label.text().strip() or roles[i] for i, (_, _, label) in enumerate(group)]
            if roles == labels == json.loads(key):
                mapping.pop(key, None)
            else:
                mapping[key] = dict(roles=roles, labels=labels)
        try:
            validate_profiles(mapping)
        except ValueError as exc:
            self.error.setText(tr(str(exc)))
            return
        if self.model:
            if self.model_key != profile_key(w.inference_ui.model_info):
                self.error.setText(tr('The model changed. Reopen keypoint definitions.'))
                return
        elif mapping != self.original:
            if self.revision != w.reviewer_api.revision() or w.annotation_commit_busy():
                self.error.setText(tr('The project changed. Read state again.'))
                return
            w.session.metadata['pose_profiles'] = mapping
            w.session.mark_metadata_dirty()
            w.update_window_title()
            if w.inference_ui.lab.active():
                w.inference_ui.lab.cancel()
                w.inference_ui.lab.config_changed()
        if self.model_key and (self.model or mapping != self.original):
            w.settings.setValue(self.model_key, encode(mapping))
            w.settings.sync()
        self.panel.refresh()
        w.region_panel.refresh_anchors()
        w.canvas.update()
        self.accept()
