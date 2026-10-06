import importlib.util
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from detection.detection_config import preset_tip

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('release_builder', ROOT/'packaging/build_release.py')
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


class PresetHelpTests(unittest.TestCase):
    def test_file_edits_and_invalid_values_have_no_builtin_fallback(self):
        with tempfile.TemporaryDirectory() as folder, patch('detection.detection_config.presets_directory', return_value=Path(folder)):
            path = Path(folder)/'custom.json'
            for value, expected in [(' Custom help ', 'Custom help'), ('', '--'), ('  ', '--'), (None, '--'), (42, '--')]:
                path.write_text(json.dumps({'preset':'General', 'aliases':['Default'], 'tips':{'dual_confidence':value}}), encoding='utf-8')
                self.assertEqual(preset_tip('General', 'dual_confidence'), expected)
                self.assertEqual(preset_tip('Default', 'dual_confidence'), expected)
                self.assertEqual(preset_tip('General', 'absent'), '--')
            for content in ('{broken', '[]', '{"preset":"General","tips":[]}', '{"preset":"General"}'):
                path.write_text(content, encoding='utf-8')
                self.assertEqual(preset_tip('General', 'dual_confidence'), '--')
            path.write_bytes(b'\xff\xfe\x80')
            self.assertEqual(preset_tip('General', 'dual_confidence'), '--')
            path.unlink()
            self.assertEqual(preset_tip('General', 'dual_confidence'), '--')

    def test_unreadable_file_returns_placeholder(self):
        with patch.object(Path, 'read_text', side_effect=PermissionError('denied')):
            self.assertEqual(preset_tip('General', 'dual_confidence'), '--')


class ReleaseTests(unittest.TestCase):
    def test_portable_versioned_names(self):
        for key in ('windows-amd64-cpu', 'windows-amd64-cuda', 'macos-arm64-native', 'macos-amd64-native', 'linux-amd64-cpu'):
            self.assertEqual(builder.release_suite_name(key, '0.55'), f'AnnotationReviewer-{key}-0.55')
            self.assertEqual(builder.release_suite_name(key, 'build-123'), f'AnnotationReviewer-{key}-build-123')
        self.assertEqual(builder.release_suite_name('linux-amd64-cpu', ''), 'AnnotationReviewer-linux-amd64-cpu')
        for tag in ('../escape', 'v1/2', '0.55 ', 'v1:', '.hidden', 'v1.'):
            with self.assertRaises(ValueError):
                builder.release_suite_name('windows-amd64-cpu', tag)

    def test_cli_plan_uses_environment_version(self):
        env = dict(os.environ, AR_RELEASE_TAG='0.55')
        result = subprocess.run([sys.executable, '-B', str(ROOT/'packaging/build_release.py'), '--plan'], env=env,
                                capture_output=True, text=True, encoding='utf-8', timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        plan = json.loads(result.stdout)
        self.assertTrue(plan['suite'].endswith('-0.55'))
        self.assertEqual(plan['release_tag'], '0.55')

    def test_workflow_archive_and_upload_use_same_version(self):
        import yaml
        workflow = yaml.safe_load((ROOT/'.github/workflows/build.yml').read_text(encoding='utf-8'))
        self.assertIn("format('build-{0}', github.run_number)", workflow['env']['AR_RELEASE_TAG'])
        uploads = [step['with'] for job in workflow['jobs'].values() for step in job['steps']
                   if str(step.get('uses', '')).startswith('actions/upload-artifact@')]
        self.assertEqual(len(uploads), 5)
        for upload in uploads:
            self.assertIn('-${{ env.AR_RELEASE_TAG }}.', upload['name'])
            self.assertEqual(upload['path'], 'release/'+upload['name'])

    def test_relative_cache_follows_relocated_project_and_child_process(self):
        script = (ROOT/'start_annotation_reviewer.bat').read_text(encoding='utf-8')
        self.assertIn('cd /d "%~dp0"', script)
        match = re.search(r'set "PYTHONPYCACHEPREFIX=([^"\r\n]+)"', script)
        self.assertIsNotNone(match)
        prefix = match.group(1)
        self.assertFalse(Path(prefix).is_absolute())
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder)/'original'
            source.mkdir()
            (source/'cache_probe_module.py').write_text('value = 1\n', encoding='utf-8')
            moved = Path(folder)/'moved'
            source.rename(moved)
            moved = moved.resolve()
            env = dict(os.environ, PYTHONPYCACHEPREFIX=prefix)
            env.pop('PYTHONDONTWRITEBYTECODE', None)
            child = 'import cache_probe_module; from pathlib import Path; print(Path(cache_probe_module.__cached__).resolve())'
            parent = 'import subprocess,sys; subprocess.run([sys.executable,"-c",'+repr(child)+'],check=True)'
            result = subprocess.run([sys.executable, '-X', 'pycache_prefix='+prefix, '-c', parent], cwd=moved,
                                    env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            cached = Path(result.stdout.strip())
            self.assertTrue(cached.is_relative_to((moved/prefix).resolve()))
            self.assertTrue(cached.is_file())
            self.assertFalse((moved/'__pycache__').exists())


if __name__ == '__main__':
    unittest.main()
