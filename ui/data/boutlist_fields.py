"""Boutlist synchronization and verification preferences."""
from app.i18n import tr
from PySide6.QtCore import Qt, QSignalBlocker
from PySide6.QtWidgets import QGridLayout, QVBoxLayout, QSizePolicy, QHeaderView
from ui.widgets import QGroupBox, QLabel, QCheckBox, QPushButton, QDialog, CyclicTriStateCheckBox
from core.boutlist_fields import mapping_from_catalog
from core.type_catalog import load_catalog
from core.reviewer_core import read_boutlist
from ui.type_settings import TypeSettingsTable, table_buttons
from ui.help_text import help_message, set_help


class FieldSettingsDialog(QDialog):
    def __init__(self, window, group):
        super().__init__(window, Qt.WindowType.Window)
        self.setProperty('reviewerChoices', True)
        self.reviewer, self.group = window, group
        sync = group == 'boutlist_sync'
        self.setWindowTitle(tr('Boutlist sync fields' if sync else 'Review fields'))
        rows = window.boutlist_sync_types if sync else window.verification_types
        self.table = TypeSettingsTable(rows, group)
        self.table.setMaximumHeight(16777215)
        layout = QVBoxLayout(self)
        layout.addWidget(self.table)
        controls = table_buttons(self.table, window,
            move=lambda direction: self.table.move_selected(direction, current_only=True))
        self.save_btn = QPushButton(tr('Save settings'))
        self.save_btn.setEnabled(False)
        scope = 'Boutlist sync fields' if sync else 'Review fields'
        self.save_btn.clicked.connect(lambda: window.save_display_settings(scope=scope))
        controls.addWidget(self.save_btn)
        layout.addLayout(controls)
        if sync:
            width = min(850,self.screen().availableGeometry().width()-40)
            self.table.setColumnWidth(0,int(width*0.27))
            self.table.setColumnWidth(1,int(width*0.13))
            self.table.setColumnWidth(2,int(width*0.25))
            self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
            self.resize(width, 580)
        else:
            self.table.horizontalHeader().setStretchLastSection(True)
            columns = sum(self.table.columnWidth(i) for i in range(self.table.columnCount()))
            margin = self.table.verticalHeader().width() + 45
            width = min(columns + margin, self.screen().availableGeometry().width() - 40)
            if width < columns + margin:
                for i in range(self.table.columnCount()):
                    self.table.setColumnWidth(i, max(38, int(self.table.columnWidth(i) * (width-margin)/columns)))
            self.resize(width, 480)

    def done(self, result):
        self.setFocus()
        rows = self.reviewer.boutlist_sync_types if self.group=='boutlist_sync' else self.reviewer.verification_types
        self.table.reset_definitions(rows)
        self.reviewer.refresh_settings_dirty_state()
        super().done(result)


class BoutlistFieldsMixin:
    def _build_boutlist_fields_group(self):
        group = QGroupBox(tr('Boutlist fields'))
        group.setSizePolicy(QSizePolicy.Policy.Preferred,QSizePolicy.Policy.Maximum)
        layout = QGridLayout(group)
        layout.setVerticalSpacing(4)
        layout.addWidget(QLabel(tr('Boutlist:')), 0, 0)
        layout.addWidget(self.default_boutlist_edit, 0, 1, 1, 3)
        layout.addWidget(self.default_boutlist_browse_btn, 0, 4)
        layout.addWidget(self.auto_open_video_check, 1, 0, 1, 3)
        self.use_relative_path_check = CyclicTriStateCheckBox(tr('Use relative path'))
        from app.settings import read_int
        self.use_relative_path_check.setCheckState(Qt.CheckState(read_int(self.settings, 'paths/relative_paths', 2, minimum=0, maximum=2)))
        self.settings.path_mode = self.use_relative_path_check.checkState().value
        self.use_relative_path_check.stateChanged.connect(self.path_format_changed)
        set_help(self.use_relative_path_check, tr('Checked: relative paths everywhere. Partial: absolute paths in Boutlist, relative elsewhere. Unchecked: absolute paths everywhere.'))
        layout.addWidget(self.use_relative_path_check, 1, 3, 1, 2)
        from PySide6.QtCore import QSettings
        from app.config import platform_settings_template_path
        template=QSettings(str(platform_settings_template_path()),QSettings.IniFormat)
        self.boutlist_sync_types = load_catalog(self.settings, 'boutlist_sync', template)
        self._boutlist_field_mapping = mapping_from_catalog(self.boutlist_sync_types, self.verification_types)
        self.sync_fields_dialog = FieldSettingsDialog(self, 'boutlist_sync')
        self.review_fields_dialog = FieldSettingsDialog(self, 'verify_types')
        self.boutlist_sync_table = self.sync_fields_dialog.table
        self.verify_types_table = self.review_fields_dialog.table
        self.edit_sync_fields_btn = QPushButton(tr('Edit sync fields'))
        self.edit_review_fields_btn = QPushButton(tr('Edit review fields'))
        self.edit_sync_fields_btn.clicked.connect(lambda: self.show_field_settings(self.sync_fields_dialog))
        self.edit_review_fields_btn.clicked.connect(lambda: self.show_field_settings(self.review_fields_dialog))
        self.sync_fields_summary = QLabel()
        self.review_fields_summary = QLabel()
        self.sync_fields_summary.setWordWrap(False)
        self.review_fields_summary.setWordWrap(False)
        self.sync_fields_summary.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.review_fields_summary.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        layout.addWidget(self.edit_sync_fields_btn, 2, 0)
        layout.addWidget(self.sync_fields_summary, 2, 1, 1, 3)
        layout.addWidget(self.edit_review_fields_btn, 3, 0)
        layout.addWidget(self.review_fields_summary, 3, 1, 1, 2)
        self.verify_before_save_check = QCheckBox(tr('Verify review status before saving'))
        self.verify_before_save_check.setChecked(str(self.settings.value('review/verify_before_save','1')).lower() in ('1','true'))
        set_help(self.verify_before_save_check, help_message('review.before_save'))
        layout.addWidget(self.verify_before_save_check, 3, 3, 1, 2)
        layout.setColumnStretch(1, 1)
        return group

    def path_format_changed(self, *_args):
        self.settings.path_mode = self.use_relative_path_check.checkState().value
        from app.config import format_settings_path, is_path_setting
        if hasattr(self, '_saved_display_values'):
            self._saved_display_values = {key: format_settings_path(value, relative=self.settings.path_mode != 0)
                if is_path_setting(key) else value for key, value in self._saved_display_values.items()}
        fields = [getattr(self, name, None) for name in ('default_boutlist_edit', 'decoder_ffmpeg_edit',
            'decoder_ffprobe_edit', 'libmpv_path_edit', 'recovery_dir_edit', 'overlay_cache_dir_edit',
            'inference_model_edit', 'inference_output_edit')]
        fields.extend(getattr(getattr(self, owner, None), name, None) for owner, name in
                      (('batch_dialog', 'out_dir_edit'), ('export_settings_dialog', 'ffmpeg_edit')))
        for field in fields:
            if field is not None:
                with QSignalBlocker(field):
                    field.setText(format_settings_path(field.text(), relative=self.settings.path_mode != 0))
        self.update_file_panel()
        if hasattr(self, '_settings_dirty_timer'):
            self.schedule_settings_dirty_state()

    def display_file_path(self, value):
        from app.config import format_settings_path
        if not value:
            return ''
        return format_settings_path(value, relative=getattr(self.settings, 'path_mode', self.settings.value('paths/relative_paths', 2)) not in (0, '0'))

    def show_field_settings(self, dialog):
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def update_field_settings_summaries(self):
        for table, label in ((self.boutlist_sync_table,self.sync_fields_summary),
                             (self.verify_types_table,self.review_fields_summary)):
            rows = table.definitions()
            label.setText(tr('{enabled} / {total} enabled',
                enabled=sum(bool(row['enabled']) for row in rows), total=len(rows)))

    def read_mapped_boutlist(self, path):
        return read_boutlist(path, field_mapping=self._boutlist_field_mapping)
