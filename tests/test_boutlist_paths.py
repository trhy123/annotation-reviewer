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

    def test_four_parent_levels_resolve_and_compare_without_cwd_dependency(self):
        target = self.root/'OriginVideos'/'实验5'/'2'/'2-M15R （00.05.47）.sqlite'
        target.parent.mkdir(parents=True)
        target.touch()
        value = os.path.relpath(target, self.project)
        with chdir(self.root):
            self.assertEqual(resolve_boutlist_path(value, self.boutlist), target)
            expected = canonical_boutlist_value('detection_file', str(target), self.boutlist)
            self.assertEqual(canonical_boutlist_value('detection_file', value, self.boutlist), expected)
            for method in (OperationsFileMixin.resolve_video_from_boutlist,
                           OperationsFileMixin.resolve_csv_from_boutlist,
                           OperationsFileMixin.resolve_trk_from_boutlist):
                self.assertEqual(method(SimpleNamespace(), value, self.boutlist), target)

    def test_project_priority_and_boutlist_folder_fallback_are_consistent(self):
        local = self.project/'file.sqlite'
        legacy = self.boutlist.parent/'file.sqlite'
        legacy.touch()
        self.assertEqual(resolve_boutlist_path('file.sqlite', self.boutlist), legacy)
        local.touch()
        self.assertEqual(resolve_boutlist_path('file.sqlite', self.boutlist), local)
        self.assertEqual(OperationsFileMixin.resolve_csv_from_boutlist(SimpleNamespace(), 'file.sqlite', self.boutlist), local)

    def test_absolute_empty_environment_and_missing_paths(self):
        target = self.root/'file.sqlite'
        target.touch()
        self.assertEqual(resolve_boutlist_path(str(target), self.boutlist), target)
        self.assertIsNone(resolve_boutlist_path('', self.boutlist))
        self.assertIsNone(resolve_boutlist_path('invalid\0path', self.boutlist))
        for method in (OperationsFileMixin.resolve_video_from_boutlist,
                       OperationsFileMixin.resolve_csv_from_boutlist,
                       OperationsFileMixin.resolve_trk_from_boutlist):
            self.assertIsNone(method(SimpleNamespace(), '  ', self.boutlist))
        self.assertEqual(resolve_boutlist_path('missing.sqlite', self.boutlist), self.project/'missing.sqlite')
        with patch.dict(os.environ, {'BOUT_PATH_TEST': str(self.root)}):
            self.assertEqual(resolve_boutlist_path('%BOUT_PATH_TEST%/file.sqlite', self.boutlist), target)
