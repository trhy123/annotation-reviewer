import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('release_assets', ROOT / 'packaging/release_assets.py')
assets = importlib.util.module_from_spec(spec)
spec.loader.exec_module(assets)


class ReleaseAssetsTests(unittest.TestCase):
    def test_release_destination_and_cuda_root(self):
        import yaml
        workflow = (ROOT / '.github/workflows/build.yml').read_text(encoding='utf-8')
        self.assertNotIn('sync-public-release', workflow)
        config = yaml.load(workflow, Loader=yaml.BaseLoader)
        destination = config['on']['workflow_dispatch']['inputs']['release_repository']
        self.assertEqual(destination['default'], 'build')
        self.assertEqual(destination['options'], ['build', 'source'])
        publish = next(step for step in config['jobs']['publish-release']['steps']
                       if step.get('name') == 'Publish or update release')
        self.assertEqual(publish['env']['GH_REPO'], '${{ github.repository }}')
        self.assertIn("inputs.release_repository == 'source'", publish['env']['SOURCE_RELEASE_TOKEN'])
        self.assertIn('${SOURCE_RELEASE_TOKEN:?', publish['run'])
        self.assertIn('export GH_REPO=trhy123/annotation-reviewer', publish['run'])
        steps = config['jobs']['windows-amd64-cuda']['steps']
        command = next(step['run'] for step in steps if '7z a ' in step.get('run', ''))
        self.assertIn('Push-Location -LiteralPath "release"', command)
        self.assertIn('"$name.7z" $name', command)

    def test_archive_scope(self):
        files = assets.analysis_files(ROOT, 'HEAD')
        self.assertTrue(assets.EXAMPLE_NOTICES <= files.keys())
        self.assertTrue(set(assets.LICENCE_FILES) <= files.keys())
        self.assertTrue(assets.PUBLIC_BACKEND_FILES <= files.keys())
        self.assertTrue(assets.PUBLIC_EXAMPLE_FILES <= files.keys())
        self.assertFalse(any('/inputs/' in name or '/output/' in name for name in files))

    def test_flat_example_utils_match_the_allowlisted_sources(self):
        def load(path):
            return (ROOT / path).read_bytes().replace(b'\r\n', b'\n')

        sources = {name: load(name) for name in assets.SHARED_MODULES}
        helpers = {path: load(path) for path in assets.PUBLIC_EXAMPLE_FILES
                   if path.startswith(assets.UTILS + '/') and path.endswith('.py')
                   and path not in assets.SHARED_MODULES.values()}
        version = assets.tomllib.loads(load(assets.BACKEND_CONFIG).decode())['project']['version']
        expected = assets.standalone_utils(sources, helpers, version)
        self.assertFalse(assets.PUBLIC_BACKEND_FILES & assets.PUBLIC_EXAMPLE_FILES)
        for path, content in expected.items():
            self.assertEqual(load(path), content, path)
            if path.endswith('.py'):
                self.assertNotRegex(content, rb'(?m)^[ \t]*from (core|media)([. ])')

    def test_analysis_backend_contains_only_reviewed_modules(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.source = Path(temp.name)
        assets.git(self.source, 'init', '-b', 'main')
        assets.git(self.source, 'config', 'user.name', 'Release test')
        assets.git(self.source, 'config', 'user.email', 'test@example.invalid')
        for name in (*assets.BACKEND_MODULES, assets.BACKEND_CONFIG):
            target = self.source / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, target)
        (self.source / 'core/private_workflow.py').write_text('PRIVATE_ALGORITHM', encoding='utf-8')
        assets.git(self.source, 'add', '.')
        assets.git(self.source, 'commit', '-m', 'Prepare the public analysis backend')
        revision = assets.git(self.source, 'rev-parse', 'HEAD').stdout.decode().strip()
        files = assets.analysis_files(self.source, revision)
        backend = {name: payload for name, payload in files.items() if name.startswith(assets.BACKEND_PROJECT + '/')}
        self.assertEqual(set(backend), assets.PUBLIC_BACKEND_FILES)
        self.assertNotIn('core/annotation_geometry.py', files)
        self.assertFalse(any(b'PRIVATE_ALGORITHM' in payload for payload in backend.values()))
        release = json.loads(backend[f'{assets.BACKEND_PACKAGE}/_release.json'])
        self.assertEqual(release['source_commit'], revision)
        for name, digest in release['files'].items():
            content = backend[f'{assets.BACKEND_PACKAGE}/{name}']
            self.assertEqual(hashlib.sha256(content).hexdigest(), digest)
            self.assertNotRegex(content, rb'(?m)^[ \t]*from (core|media)([. ])')
        self.assertEqual(set(release['files']), assets.BACKEND_MODULES)
