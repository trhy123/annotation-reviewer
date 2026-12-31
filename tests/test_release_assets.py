import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
import zipfile


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('release_assets', ROOT / 'packaging/release_assets.py')
assets = importlib.util.module_from_spec(spec)
spec.loader.exec_module(assets)


class ReleaseAssetsTests(unittest.TestCase):
    def test_tutorial_files(self):
        name = assets.TUTORIAL_ARCHIVE
        self.assertTrue(assets.checked_asset(name))
        self.assertFalse(assets.platform_archive(name))
        with zipfile.ZipFile(ROOT / "docs/tutorials" / name) as archive:
            self.assertIsNone(archive.testzip())
            for path in ("README.md", "README_zh.md", "inputs/Trial1.csv", "inputs/Trial2.csv"):
                self.assertIn("LightStudy/" + path, archive.namelist())
        notes = assets.release_notes("owner/app", "1.0", [name])
        self.assertIn("/download/1.0/LightStudy.zip", notes)
        self.assertIn("#### Tutorials", notes)
        for link in assets.TUTORIAL_VIDEOS:
            self.assertIn(link, notes)
        self.assertNotIn("#### Analysis and statistics example", notes)

    def test_chinese_manual_editions_are_distinct(self):
        base = 'AnnotationReviewer_UserDocumentation_20261228_'
        self.assertIn('Chinese UI', assets.manual_pdf_label(base + 'zh_cn.pdf'))
        self.assertEqual(assets.manual_pdf_label(base + 'zh-cn.pdf'),
                         assets.manual_pdf_label(base + 'zh_cn.pdf'))
        self.assertNotEqual(assets.manual_pdf_label(base + 'zh.pdf'),
                            assets.manual_pdf_label(base + 'zh-cn.pdf'))
        self.assertIsNone(assets.manual_pdf_label(base + 'unknown.pdf'))

    def test_partial_release_preserves_unselected_assets_and_notes(self):
        sys.path.insert(0, str(ROOT / 'packaging'))
        try:
            import publish_release as publisher
        finally:
            sys.path.pop(0)
        repo, tag = 'example/app', '0.82'
        wheel = 'ar_analysis_geometry-2.0.0+g123456abcdef-py3-none-any.whl'
        old = ['AnnotationReviewer-windows-amd64-cpu-0.82.zip',
               'AnnotationReviewer_UserDocumentation_20261225_en.pdf']
        previous = assets.release_notes(repo, tag, old + [assets.EXAMPLE_ARCHIVE, assets.TUTORIAL_ARCHIVE])
        previous = previous.replace('/download/0.82/', '/download/0.78/').replace(
            'Original software', 'Custom note.\n\nOriginal software')
        updated = publisher.updated_notes(repo, tag, old + [wheel], previous, [wheel], 'a'*40, False)
        names = old + [wheel, assets.EXAMPLE_ARCHIVE, assets.TUTORIAL_ARCHIVE]
        body = publisher.updated_notes(repo, tag, names, updated, [assets.EXAMPLE_ARCHIVE], 'b'*40, False)
        self.assertNotIn('/download/0.78/', body)
        self.assertEqual(body.count('Custom note.'), 1)
        self.assertEqual(body.count('/download/0.82/'), 4)
        self.assertIn('2.0.0%2Bg123456abcdef', body)
        self.assertIn('a'*40, body)
        self.assertIn('b'*40, body)
        self.assertEqual(publisher.component(wheel), publisher.component(wheel.replace('abcd', '1234')))
        self.assertNotEqual(publisher.component(old[1]), publisher.component(old[1].replace('_en', '_zh')))
        intel = 'AnnotationReviewer-macos-Intel-native-0.82.zip'
        legacy = intel.replace('-Intel-', '-amd64-')
        self.assertEqual(publisher.component(legacy), intel)
        # Refresh a release made before tutorials had a separate section.
        previous = body.replace('#### Tutorials', '#### Analysis and statistics example').replace(
            '\n\n#### Analysis and statistics example\n\n- [Example', '\n- [Example')
        previous = previous.replace('<!-- /ar:builds -->', f'- {legacy}: `{"c"*40}`\n<!-- /ar:builds -->')
        updated = publisher.updated_notes(repo, tag, names, previous, [old[1]], 'd'*40, False)
        self.assertEqual(updated.count('#### Tutorials'), 1)
        for link in assets.TUTORIAL_VIDEOS:
            self.assertEqual(updated.count(link), 1)
        self.assertLess(updated.index('#### Tutorials'), updated.index('LightStudy.zip'))
        self.assertLess(updated.index('LightStudy.zip'), updated.index('#### Analysis and statistics example'))
        self.assertEqual(updated, body.replace('/blob/0.82/docs/', f'/blob/{"d"*40}/docs/'))
        video = '- [Tutorial videos](https://example.org/videos)'
        linked = updated.replace('\n\n#### Analysis', '\n' + video + '\n\n#### Analysis')
        self.assertEqual(publisher.updated_notes(repo, tag, names, linked, [old[1]], 'd'*40, False), linked)
        app_only = publisher.updated_notes(repo, tag, [intel], '', [intel], 'b'*40, False)
        self.assertEqual(app_only.count('youtube.com/playlist?'), 2)
        self.assertNotIn('LightStudy.zip', app_only)
        self.assertNotIn('Component source commits', app_only)
        files = {n: {'digest': 'sha256:' + 'c'*64} for n in names}
        files['SHA256SUMS.txt'] = {}
        self.assertEqual(len(publisher.checksums(files).splitlines()), len(names))
        files[wheel] = {}
        with self.assertRaises(ValueError):
            publisher.checksums(files)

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
