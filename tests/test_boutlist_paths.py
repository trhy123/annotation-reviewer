import os
from contextlib import chdir
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from app.config import canonical_boutlist_value, resolve_boutlist_path
from ui.operations.file import OperationsFileMixin


class BoutlistPathTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.project = self.root/'a'/'b'/'c'/'application'
        self.project.mkdir(parents=True)
        self.boutlist = self.project.parent/'tethered_boutlist.csv'
        self.enterContext(patch('app.config.PROJECT_DIR', self.project))
        self.enterContext(patch('ui.operations.file.SCRIPT_DIR', self.project))


    def test_legacy_sync_settings_migrate_without_losing_custom_mapping(self):
        from PySide6.QtCore import QSettings
        from app.settings import migrate_annotation_file_settings
        settings = QSettings(str(self.root/'settings.ini'), QSettings.IniFormat)
        for suffix, value in (('order', 18), ('column', 'ResearchFile'), ('enabled', 1)):
            settings.setValue('boutlist_sync/detection_file/' + suffix, value)
        settings.setValue('boutlist_fields/detection_csv', 'detection_csv')
        migrate_annotation_file_settings(settings)
        self.assertEqual(settings.value('boutlist_sync/annotation_file/order'), 18)
        self.assertEqual(settings.value('boutlist_sync/annotation_file/column'), 'ResearchFile')
        self.assertEqual(settings.value('boutlist_fields/annotation_file'), 'annotation_file')
        self.assertFalse(any('detection_' in key for key in settings.allKeys()))

    def test_path_modes_serialize_settings_and_boutlist_consistently(self):
        from PySide6.QtCore import QSettings
        from app.settings import OrderedSettings
        from app.config import boutlist_path_value
        path=self.project/'files'/'data.sqlite';path.parent.mkdir();path.touch()
        settings=OrderedSettings(str(self.root/'settings.ini'),QSettings.IniFormat)
        for mode in (2,1,0):
            settings.setValue('paths/relative_paths',mode)
            settings.setValue('paths/last_csv_dir',str(path.parent))
            stored=Path(str(settings.value('paths/last_csv_dir')))
            self.assertEqual(stored.is_absolute(),mode==0)
            value=boutlist_path_value('annotation_file',str(path),self.boutlist,relative=mode==2)
            self.assertEqual(Path(value).is_absolute(),mode!=2)
            self.assertEqual(resolve_boutlist_path(value,self.boutlist),path)
        settings.setValue('decoder/ffmpeg_path','ffmpeg')
        self.assertEqual(settings.value('decoder/ffmpeg_path'),'ffmpeg')
        settings.setValue('paths/relative_paths',2)
        self.assertFalse(Path(settings.value('paths/last_csv_dir')).is_absolute())

    def test_numeric_identifiers_keep_digits_and_zero_prefix_when_mapped_to_custom_columns(self):
        from app.config import boutlist_display_value, update_boutlist_cells_preserve_text
        import csv
        name='00012345678901234567890123'
        for key in ('bout_id','trial_id','phase','review_notes'):
            self.assertEqual(boutlist_display_value(key,name),name)
        path=self.root/'names.csv';path.write_text('Event,value\nold,1\n',encoding='utf-8-sig')
        update_boutlist_cells_preserve_text(path,0,{'bout_id':name},field_mapping={'bout_id':'Event'})
        with path.open(encoding='utf-8-sig',newline='') as stream:self.assertEqual(next(csv.DictReader(stream))['Event'],name)

    def test_four_parent_levels_resolve_and_compare_without_cwd_dependency(self):
        target = self.root/'OriginVideos'/'实验5'/'2'/'2-M15R （00.05.47）.sqlite'
        target.parent.mkdir(parents=True)
        target.touch()
        value = os.path.relpath(target, self.project)
        with chdir(self.root):
            self.assertEqual(resolve_boutlist_path(value, self.boutlist), target)
            expected = canonical_boutlist_value('annotation_file', str(target), self.boutlist)
            self.assertEqual(canonical_boutlist_value('annotation_file', value, self.boutlist), expected)
            for method in (OperationsFileMixin.resolve_video_from_boutlist,
                           OperationsFileMixin.resolve_annotation_from_boutlist,
                           OperationsFileMixin.resolve_trk_from_boutlist):
                self.assertEqual(method(SimpleNamespace(), value, self.boutlist), target)

    def test_project_priority_and_boutlist_folder_fallback_are_consistent(self):
        local = self.project/'file.sqlite'
        legacy = self.boutlist.parent/'file.sqlite'
        legacy.touch()
        self.assertEqual(resolve_boutlist_path('file.sqlite', self.boutlist), legacy)
        local.touch()
        self.assertEqual(resolve_boutlist_path('file.sqlite', self.boutlist), local)
        self.assertEqual(OperationsFileMixin.resolve_annotation_from_boutlist(SimpleNamespace(), 'file.sqlite', self.boutlist), local)

    def test_absolute_empty_environment_and_missing_paths(self):
        target = self.root/'file.sqlite'
        target.touch()
        self.assertEqual(resolve_boutlist_path(str(target), self.boutlist), target)
        self.assertIsNone(resolve_boutlist_path('', self.boutlist))
        self.assertIsNone(resolve_boutlist_path('invalid\0path', self.boutlist))
        for method in (OperationsFileMixin.resolve_video_from_boutlist,
                       OperationsFileMixin.resolve_annotation_from_boutlist,
                       OperationsFileMixin.resolve_trk_from_boutlist):
            self.assertIsNone(method(SimpleNamespace(), '  ', self.boutlist))
        self.assertEqual(resolve_boutlist_path('missing.sqlite', self.boutlist), self.project/'missing.sqlite')
        with patch.dict(os.environ, {'BOUT_PATH_TEST': str(self.root)}):
            self.assertEqual(resolve_boutlist_path('%BOUT_PATH_TEST%/file.sqlite', self.boutlist), target)
