import hashlib
import importlib.util
from io import BytesIO
import json
import shutil
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('public_release_sync', ROOT / 'packaging/sync_public_release.py')
syncer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(syncer)


class PublicReleaseSyncTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.source = root / 'source'
        self.public = root / 'public'
        for folder in (self.source, self.public):
            folder.mkdir()
            syncer.git(folder, 'init', '-b', 'main')
            syncer.git(folder, 'config', 'user.name', 'Release test')
            syncer.git(folder, 'config', 'user.email', 'test@example.invalid')
        (self.source / 'docs/zh').mkdir(parents=True)
        (self.source / 'docs/zh/00_操作手册.md').write_text('Version 0.58 manual', encoding='utf-8')
        (self.source / 'docs/en').mkdir()
        (self.source / syncer.MANUAL_EN).write_text('English manual', encoding='utf-8')
        (self.source / 'docs/build').mkdir()
        (self.source / 'docs/build/build_manual.py').write_text('print("documentation builder")\n', encoding='utf-8')
        (self.source / 'ARCHITECTURE.md').write_text('Architecture', encoding='utf-8')
        (self.source / 'private_application.py').write_text('PRIVATE_APPLICATION_SENTINEL', encoding='utf-8')
        example = self.source / 'examples/analysis_example'
        (example / 'utils').mkdir(parents=True)
        (example / 'utils/readers.py').write_text('def read(): pass\n', encoding='utf-8')
        (example / 'inputs').mkdir()
        (example / 'inputs/private.csv').write_text('PRIVATE_SAMPLE_SENTINEL', encoding='utf-8')
        (self.source / 'README.md').write_text('Private developer README', encoding='utf-8')
        (self.source / 'README_zh.md').write_text('中文项目说明', encoding='utf-8')
        syncer.git(self.source, 'add', '.')
        syncer.git(self.source, 'commit', '-m', 'Private release source')
        syncer.git(self.source, 'tag', '0.58')
        self.source_commit = self.head(self.source)
        (self.public / 'README.md').write_text('Public channel', encoding='utf-8')
        syncer.git(self.public, 'add', '.')
        syncer.git(self.public, 'commit', '-m', 'Independent public root')
        self.public_root = self.head(self.public)
        remote = root / 'public.git'
        syncer.run(['git', 'init', '--bare', str(remote)])
        syncer.git(self.public, 'remote', 'add', 'origin', str(remote))
        syncer.git(self.public, 'push', '-u', 'origin', 'main')
        self.archive = 'AnnotationReviewer-windows-amd64-cpu-0.58.zip'
        binary = b'Original private platform archive\x00\xff'
        digest = hashlib.sha256(binary).hexdigest()
        self.source_assets = {self.archive: binary, 'SHA256SUMS.txt': f'{digest}  {self.archive}\n'.encode()}
        self.source_release = {'name': 'Annotation Reviewer v0.58', 'draft': False, 'prerelease': False,
                               'assets': [self.asset(name, data) for name, data in self.source_assets.items()]}
        self.public_release = None
        self.public_assets = {}
        self.writes = []

    @staticmethod
    def head(folder):
        return syncer.git(folder, 'rev-parse', 'HEAD').stdout.decode().strip()

    @staticmethod
    def asset(name, data):
        return {'name': name, 'size': len(data), 'digest': 'sha256:' + hashlib.sha256(data).hexdigest()}

    def fake_api(self, public, endpoint, allow_missing=False):
        if endpoint.endswith('/releases/tags/0.58'):
            if not public:
                return self.source_release
            return self.public_release if self.public_release and not self.public_release['draft'] else None
        return {'private': not public, 'fork': False, 'description': 'Video annotation review tool'}

    def fake_gh(self, public, *args, check=True):
        if args[:2] == ('api', f'repos/{syncer.PUBLIC_REPOSITORY}/releases?per_page=100'):
            self.assertTrue(public)
            self.assertIn('--paginate', args)
            self.assertIn('--slurp', args)
            pages = getattr(self, 'public_release_pages', [[self.public_release] if self.public_release else []])
            return subprocess.CompletedProcess(args, 0, stdout=json.dumps(pages).encode(), stderr=b'')
        elif args[:2] == ('release', 'download'):
            folder = Path(args[args.index('--dir') + 1])
            blobs = self.public_assets if public else self.source_assets
            for index, value in enumerate(args):
                if value == '--pattern':
                    name = args[index + 1]
                    (folder / name).write_bytes(blobs[name])
        elif args[:2] == ('release', 'create'):
            self.assertIsNone(self.public_release, 'An existing draft must not be recreated.')
            self.writes.append('create')
            self.assertTrue(public)
            self.assertIn('--draft', args)
            self.assertIn('--verify-tag', args)
            notes=Path(args[args.index('--notes-file')+1]).read_text(encoding='utf-8')
            self.assertIn(syncer.MANUAL_EN,notes)
            self.assertIn(syncer.MANUAL_ZH,notes)
            self.public_release = {'tag_name': args[2], 'draft': True, 'assets': []}
        elif args[:2] == ('release', 'upload'):
            self.writes.append('upload')
            self.assertNotIn('--clobber', args)
            for value in args[args.index('--repo') + 2:]:
                path = Path(value)
                self.public_assets[path.name] = path.read_bytes()
                self.public_release['assets'].append(self.asset(path.name, path.read_bytes()))
        elif args[:3] == ('api', '--method', 'PATCH'):
            self.writes.append('description')
            self.assertIn('description=' + syncer.description('Video annotation review tool'), args)
        else:
            self.fail(f'Unexpected GitHub operation: {args}')
        return subprocess.CompletedProcess(args, 0, stdout=b'', stderr=b'')

    def sync(self, tag='0.58'):
        with patch.object(syncer, 'api', side_effect=self.fake_api), patch.object(syncer, 'gh', side_effect=self.fake_gh):
            syncer.sync(self.source, self.public, tag=tag)

    def test_manual_workflow_and_separate_credentials(self):
        import yaml
        workflow = yaml.safe_load((ROOT / '.github/workflows/sync-public-release.yml').read_text(encoding='utf-8'))
        self.assertEqual(set(workflow.get('on', workflow.get(True))), {'workflow_dispatch'})
        self.assertEqual(workflow['permissions'], {'contents': 'read'})
        steps = workflow['jobs']['sync']['steps']
        source_checkout = next(step for step in steps if step.get('with', {}).get('path') == 'source')
        public_checkout = next(step for step in steps if step.get('with', {}).get('path') == 'public')
        self.assertFalse(source_checkout['with']['persist-credentials'])
        self.assertEqual(public_checkout['with']['repository'], syncer.PUBLIC_REPOSITORY)
        self.assertEqual(public_checkout['with']['token'], '${{ secrets.PUBLIC_RELEASE_TOKEN || secrets.SOURCE_RELEASE_TOKEN }}')
        sync_step = steps[-1]
        self.assertEqual(source_checkout['with']['repository'], syncer.SOURCE_REPOSITORY)
        self.assertEqual(source_checkout['with']['token'], '${{ secrets.SOURCE_RELEASE_TOKEN || github.token }}')
        self.assertEqual(sync_step['env']['SOURCE_TOKEN'], '${{ secrets.SOURCE_RELEASE_TOKEN || github.token }}')
        self.assertNotIn('${{ inputs.', sync_step['run'])
        self.assertNotIn('packaging/PUBLIC_RELEASE.md', json.dumps(workflow))
        build = yaml.safe_load((ROOT / '.github/workflows/build.yml').read_text(encoding='utf-8'))
        trigger = next(step for step in build['jobs']['publish-release']['steps']
                       if step.get('name') == 'Sync public trial channel from this build account')
        self.assertEqual(trigger['if'], "${{ inputs.release_repository == 'source' || github.repository == 'trhy123/annotation-reviewer' }}")
        self.assertIn('--repo "${GITHUB_REPOSITORY}"', trigger['run'])
        self.assertIn('release_tag=${AR_RELEASE_TAG}', trigger['run'])

    def test_document_export_includes_scripts_and_excludes_application(self):
        files = syncer.documents(self.source, self.source_commit, 'refs/tags/0.58', '0.58', None)
        self.assertIn('docs/build/build_manual.py', files)
        self.assertIn('examples/analysis_example/utils/readers.py', files)
        self.assertNotIn('examples/analysis_example/inputs/private.csv', files)
        self.assertNotIn('private_application.py', files)
        source_readme = syncer.git(self.source, 'show', 'refs/tags/0.58:README.md').stdout
        self.assertTrue(files['README.md'].endswith(b'\n---\n\n' + source_readme))
        syncer.write_documents(self.public, files)
        syncer.check_public_tree(self.public)
        self.assertEqual((self.public / 'docs/build/build_manual.py').read_bytes(), files['docs/build/build_manual.py'])
        self.assertNotEqual(self.head(self.public), self.source_commit)
        self.assertNotEqual(syncer.git(self.public, 'cat-file', '-e', self.source_commit, check=False).returncode, 0)
        syncer.git(self.source,'mv','docs/zh/00_操作手册.md','docs/00_操作手册.md')
        syncer.git(self.source,'commit','-m','Legacy manual layout fixture')
        with self.assertRaisesRegex(ValueError,'docs/en and docs/zh'):
            syncer.documents(self.source,self.head(self.source),'main','',None)

    def test_bilingual_manuals_export_without_architecture_or_broken_index_links(self):
        english = 'docs/en/00_Annotation_Reviewer_User_Manual.md'
        (self.source / english).write_text('English manual', encoding='utf-8')
        for language in ('zh', 'en'):
            (self.source / f'docs/{language}/ARCHITECTURE.md').write_text('Architecture', encoding='utf-8')
        (self.source / 'README.md').write_text('English\n\n[Architecture](docs/en/ARCHITECTURE.md)\n',encoding='utf-8')
        (self.source / 'README_zh.md').write_text('中文\n\n[架构](docs/zh/ARCHITECTURE.md)\n',encoding='utf-8')
        (self.source / 'docs/README.md').write_text('[Architecture](en/ARCHITECTURE.md)\n[Manual](en/00_Annotation_Reviewer_User_Manual.md)\n',encoding='utf-8')
        (self.source / 'docs/en/README.md').write_text('Redundant index',encoding='utf-8')
        syncer.git(self.source, 'add', '.')
        syncer.git(self.source, 'commit', '-m', 'Add bilingual documentation')
        files = syncer.documents(self.source, self.head(self.source), 'main', '', None)
        self.assertIn(f']({english})'.encode(), files['README.md'])
        self.assertIn(b'](docs/zh/00_', files['README.md'])
        self.assertIn('README_zh.md',files)
        self.assertNotIn('docs/zh/ARCHITECTURE.md', files)
        self.assertNotIn('docs/en/ARCHITECTURE.md', files)
        self.assertNotIn(b'ARCHITECTURE.md', b''.join(files.values()))
        self.assertIn('docs/README.md', files)
        self.assertIn('docs/en/README.md', files)
        self.assertNotIn(b'None', files['README.md'])

    def test_packaging_images_sync_and_legacy_architecture_is_removed(self):
        (self.source / 'packaging/icons').mkdir(parents=True)
        images = {'packaging/app.ico': b'icon', 'packaging/icons/logo.PNG': b'png'}
        for name, content in images.items():
            (self.source / name).write_bytes(content)
        (self.source / 'packaging/private.py').write_text('private', encoding='utf-8')
        syncer.git(self.source, 'add', '.')
        syncer.git(self.source, 'commit', '-m', 'Add packaging assets')
        (self.public / 'ARCHITECTURE.md').write_text('Old architecture', encoding='utf-8')
        syncer.git(self.public, 'add', '.')
        syncer.git(self.public, 'commit', '-m', 'Legacy public architecture')
        files = syncer.documents(self.source, self.head(self.source), 'main', '', None)
        self.assertNotIn('ARCHITECTURE.md', files)
        self.assertNotIn(b'ARCHITECTURE.md', files['README.md'])
        self.assertNotIn('packaging/private.py', files)
        syncer.write_documents(self.public, files)
        self.assertFalse((self.public / 'ARCHITECTURE.md').exists())
        for name, content in images.items():
            self.assertEqual((self.public / name).read_bytes(), content)
        syncer.check_public_tree(self.public)
        self.assertFalse(syncer.public_path('packaging/private.py'))
        (self.source / 'ARCHITECTURE.md').unlink()
        syncer.git(self.source, 'add', '-A')
        syncer.git(self.source, 'commit', '-m', 'Remove source architecture')
        syncer.documents(self.source, self.head(self.source), 'main', '', None)

    def test_unexpected_public_source_is_rejected(self):
        (self.public / 'application.py').write_text('Do not publish this', encoding='utf-8')
        syncer.git(self.public, 'add', '.')
        syncer.git(self.public, 'commit', '-m', 'Unexpected source')
        with self.assertRaisesRegex(ValueError, 'Unexpected file'):
            self.sync()
        self.assertEqual(self.writes, [])

    def test_flat_example_utils_match_the_allowlisted_sources(self):
        def load(path):
            return (ROOT / path).read_bytes().replace(b'\r\n', b'\n')

        sources = {name: load(name) for name in syncer.SHARED_MODULES}
        helpers = {path: load(path) for path in syncer.PUBLIC_EXAMPLE_FILES
                   if path.startswith(syncer.UTILS + '/') and path.endswith('.py')
                   and path not in syncer.SHARED_MODULES.values()}
        version = syncer.tomllib.loads(load(syncer.BACKEND_CONFIG).decode())['project']['version']
        expected = syncer.standalone_utils(sources, helpers, version)
        self.assertFalse(syncer.PUBLIC_BACKEND_FILES & syncer.PUBLIC_EXAMPLE_FILES)
        for path, content in expected.items():
            self.assertEqual(load(path), content, path)
            if path.endswith('.py'):
                self.assertNotRegex(content, rb'(?m)^[ \t]*from (core|media)([. ])')

    def test_analysis_backend_contains_only_reviewed_modules(self):
        for name in (*syncer.BACKEND_MODULES, syncer.BACKEND_CONFIG):
            target = self.source / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, target)
        (self.source / 'core/private_workflow.py').write_text('PRIVATE_ALGORITHM', encoding='utf-8')
        syncer.git(self.source, 'add', '.')
        syncer.git(self.source, 'commit', '-m', 'Prepare the public analysis backend')
        revision = self.head(self.source)
        files = syncer.documents(self.source, revision, 'main', '', None)
        backend = {name: payload for name, payload in files.items() if name.startswith(syncer.BACKEND_PROJECT + '/')}
        self.assertEqual(set(backend), syncer.PUBLIC_BACKEND_FILES)
        self.assertNotIn('core/annotation_geometry.py', files)
        self.assertFalse(any(b'PRIVATE_ALGORITHM' in payload for payload in backend.values()))
        release = json.loads(backend[f'{syncer.BACKEND_PACKAGE}/_release.json'])
        self.assertEqual(release['source_commit'], revision)
        for name, digest in release['files'].items():
            content = backend[f'{syncer.BACKEND_PACKAGE}/{name}']
            self.assertEqual(hashlib.sha256(content).hexdigest(), digest)
            self.assertNotRegex(content, rb'(?m)^[ \t]*from (core|media)([. ])')
        self.assertEqual(set(release['files']), syncer.BACKEND_MODULES)

    def test_readme_tracks_selected_revision_and_refreshes_on_document_sync(self):
        original_readme = syncer.git(self.source, 'show', 'refs/tags/0.58:README.md').stdout
        updated_readme = b'# Updated source README\n\nNew feature documentation.\n'
        (self.source / 'README.md').write_bytes(updated_readme)
        syncer.git(self.source, 'add', 'README.md')
        syncer.git(self.source, 'commit', '-m', 'Update source README')
        version_files = syncer.documents(self.source, self.source_commit, 'refs/tags/0.58', '0.58', None)
        self.assertTrue(version_files['README.md'].endswith(b'\n---\n\n' + original_readme))
        self.sync(tag='')
        public_readme = (self.public / 'README.md').read_bytes()
        self.assertTrue(public_readme.endswith(b'\n---\n\n' + updated_readme))
        self.assertIn(syncer.DESCRIPTION_PREFIX.encode('utf-8'), (self.public/'README_zh.md').read_bytes().split(b'\n---\n\n',1)[0])
        first_sync = self.head(self.public)
        self.sync(tag='')
        self.assertEqual(self.head(self.public), first_sync)

    def test_document_symlink_is_rejected_without_following_it(self):
        blob = syncer.git(self.source, 'rev-parse', 'HEAD:private_application.py').stdout.decode().strip()
        syncer.git(self.source, 'update-index', '--add', '--cacheinfo', f'120000,{blob},docs/shortcut')
        syncer.git(self.source, 'commit', '-m', 'Symlink in documents')
        with self.assertRaisesRegex(ValueError, 'symlink'):
            syncer.documents(self.source, self.head(self.source), 'main', '', None)

    def test_unsafe_and_duplicate_checksum_entries_are_rejected(self):
        path = Path(self.temp.name) / 'SHA256SUMS.txt'
        digest = 'a' * 64
        for text in (f'{digest}  ../escape.zip\n', f'{digest}  .git/config\n',
                     f'{digest}  {self.archive}\n{digest}  {self.archive}\n', 'malformed\n', ''):
            with self.subTest(text=text):
                path.write_text(text, encoding='utf-8')
                with self.assertRaises(ValueError):
                    syncer.checksums(path)

    def test_analysis_attachments_require_tagged_contents_and_checksums(self):
        files = dict.fromkeys(syncer.PUBLIC_EXAMPLE_FILES | syncer.PUBLIC_BACKEND_FILES, b'approved')
        version = f'1.0.0+g{self.source_commit[:12]}'
        files[f'{syncer.BACKEND_PACKAGE}/_release.json'] = json.dumps({'version': version}).encode()
        wheel_name = syncer.backend_wheel_name(files)
        dist = wheel_name.removesuffix('-py3-none-any.whl') + '.dist-info'
        source = {name.removeprefix('examples/'): files[name] for name in syncer.PUBLIC_EXAMPLE_FILES}
        prefix = f'{syncer.BACKEND_PROJECT}/src/'
        wheel = {name.removeprefix(prefix): data for name, data in files.items() if name.startswith(prefix)}
        wheel.update({f'{dist}/{name}': b'metadata' for name in ('METADATA', 'WHEEL', 'RECORD', 'top_level.txt')})

        def archive(entries):
            stream = BytesIO()
            with ZipFile(stream, 'w') as output:
                for name, data in entries.items():
                    output.writestr(name, data)
            return stream.getvalue()

        self.source_assets[syncer.EXAMPLE_ARCHIVE] = archive(source)
        self.source_assets[wheel_name] = archive(wheel)
        self.assertFalse(syncer.checked_asset('unrelated-1.0.0-py3-none-any.whl'))
        self.assertFalse(syncer.platform_archive(syncer.EXAMPLE_ARCHIVE))

        def prepare(*, checksum_wheel=True):
            checksummed = [self.archive, syncer.EXAMPLE_ARCHIVE]
            if checksum_wheel:
                checksummed.append(wheel_name)
            self.source_assets['SHA256SUMS.txt'] = ''.join(
                f'{hashlib.sha256(self.source_assets[name]).hexdigest()}  {name}\n' for name in checksummed
            ).encode()
            self.source_release['assets'] = [self.asset(name, data) for name, data in self.source_assets.items()]
            with tempfile.TemporaryDirectory() as folder, patch.object(syncer, 'gh', side_effect=self.fake_gh):
                return syncer.prepare_assets(self.source_release, '0.58', Path(folder), files)

        self.assertEqual(set(prepare()), set(self.source_assets))
        with self.assertRaisesRegex(ValueError, 'exactly cover'):
            prepare(checksum_wheel=False)
        self.source_assets[syncer.EXAMPLE_ARCHIVE] = archive(dict(source, **{'analysis_example/private.csv': b'private'}))
        with self.assertRaisesRegex(ValueError, 'Example archive differs'):
            prepare()
        self.source_assets[syncer.EXAMPLE_ARCHIVE] = archive(source)
        self.source_assets[wheel_name] = archive(dict(wheel, **{'ar_analysis_geometry/__init__.py': b'changed'}))
        with self.assertRaisesRegex(ValueError, 'Backend wheel differs'):
            prepare()

    def test_bad_checksum_fails_before_public_writes(self):
        self.source_assets['SHA256SUMS.txt'] = f'{"0" * 64}  {self.archive}\n'.encode()
        self.source_release['assets'] = [self.asset(name, data) for name, data in self.source_assets.items()]
        with self.assertRaisesRegex(ValueError, 'SHA-256 mismatch'):
            self.sync()
        self.assertEqual(self.head(self.public), self.public_root)
        self.assertEqual(self.writes, [])

    def test_manifest_must_cover_all_archives(self):
        extra = 'AnnotationReviewer-linux-amd64-cpu-0.58.zip'
        self.source_assets[extra] = b'Another platform'
        self.source_release['assets'].append(self.asset(extra, self.source_assets[extra]))
        with self.assertRaisesRegex(ValueError, 'exactly cover'):
            self.sync()
        self.assertEqual(self.writes, [])

    def test_sync_uploads_both_verified_manual_pdfs(self):
        manual_names = [f'AnnotationReviewer_UserDocumentation_20261124_{language}.pdf'
                        for language in ('en', 'zh')]
        for name in manual_names:
            self.source_assets[name] = (f'%PDF-1.5 {name}').encode()
        self.source_assets['SHA256SUMS.txt'] = ''.join(
            f'{hashlib.sha256(data).hexdigest()}  {name}\n'
            for name, data in self.source_assets.items() if syncer.checked_asset(name)
        ).encode()
        self.source_release['assets'] = [self.asset(name, data) for name, data in self.source_assets.items()]
        old_pdf = 'Annotation.Reviewer.User.Documentation.English.version.20261123.pdf'
        self.source_assets[old_pdf] = b'An older manual retained on the source release'
        self.source_release['assets'].append(self.asset(old_pdf, self.source_assets[old_pdf]))
        self.sync()
        self.assertEqual(self.public_assets, {name: data for name, data in self.source_assets.items() if name != old_pdf})
        notes = syncer.release_notes(syncer.PUBLIC_REPOSITORY, '0.58', self.public_assets)
        self.assertNotIn(old_pdf, notes)
        for name in manual_names:
            self.assertIn('/releases/download/0.58/' + name, notes)
        self.assertIn('AnnotationReviewer-Manual-zh.pdf', syncer.release_notes(
            syncer.PUBLIC_REPOSITORY, '0.71', ['AnnotationReviewer-Manual-zh.pdf']))

    def test_repeat_preserves_manual_pdf_and_newer_documentation(self):
        self.sync()
        first_tag = syncer.git(self.public, 'rev-parse', 'refs/tags/0.58').stdout
        self.assertEqual(self.public_assets, self.source_assets)
        self.assertEqual(syncer.git(self.public, 'rev-parse', 'HEAD^').stdout.decode().strip(), self.public_root)
        self.public_assets['用户文档.pdf'] = b'Manually uploaded PDF'
        self.public_release['assets'].append(self.asset('用户文档.pdf', self.public_assets['用户文档.pdf']))
        self.public_release['draft'] = False
        (self.source / 'docs/zh/00_操作手册.md').write_text('Newer manual', encoding='utf-8')
        syncer.git(self.source, 'add', '.')
        syncer.git(self.source, 'commit', '-m', 'Newer documentation')
        self.sync(tag='')
        newer_head = self.head(self.public)
        self.sync()
        self.assertEqual(self.head(self.public), newer_head)
        self.assertEqual((self.public / 'docs/zh/00_操作手册.md').read_text(encoding='utf-8'), 'Newer manual')
        self.assertEqual(syncer.git(self.public, 'rev-parse', 'refs/tags/0.58').stdout, first_tag)
        self.assertIn('用户文档.pdf', self.public_assets)
        self.assertEqual(self.writes.count('upload'), 1)

    def test_interrupted_draft_upload_is_resumable(self):
        self.sync()
        self.public_release['assets'] = [item for item in self.public_release['assets'] if item['name'] != self.archive]
        del self.public_assets[self.archive]
        self.sync()
        self.assertEqual(self.public_assets, self.source_assets)
        self.assertEqual(self.writes.count('create'), 1)
        self.assertEqual(self.writes.count('upload'), 2)

    def test_draft_release_on_later_page_is_reused(self):
        self.sync()
        first_tag = syncer.git(self.public, 'rev-parse', 'refs/tags/0.58').stdout
        self.public_release_pages = [[{'tag_name': f'other-{index}'} for index in range(100)],
                                     [self.public_release]]
        self.sync()
        self.assertEqual(self.writes.count('create'), 1)
        self.assertEqual(self.writes.count('upload'), 1)
        self.assertTrue(self.public_release['draft'])
        self.assertEqual(syncer.git(self.public, 'rev-parse', 'refs/tags/0.58').stdout, first_tag)

    def test_existing_asset_mismatch_is_not_overwritten(self):
        self.sync()
        self.public_release['assets'][0]['digest'] = 'sha256:' + '0' * 64
        before = list(self.writes)
        with self.assertRaisesRegex(ValueError, 'Existing public attachment differs'):
            self.sync()
        self.assertEqual(self.writes, before)

    def test_missing_attachment_on_published_version_is_not_added(self):
        self.sync()
        self.public_release['draft'] = False
        self.public_release['assets'] = []
        before = list(self.writes)
        with self.assertRaisesRegex(ValueError, 'Only a draft Release'):
            self.sync()
        self.assertEqual(self.writes, before)

    def test_existing_assets_without_api_digests_are_downloaded_for_verification(self):
        self.sync()
        for item in self.public_release['assets']:
            item.pop('digest')
        self.sync()
        self.assertEqual(self.writes.count('upload'), 1)

    def test_tag_provenance_is_never_replaced(self):
        self.sync()
        first_tag = syncer.git(self.public, 'rev-parse', 'refs/tags/0.58').stdout
        (self.source / 'docs/zh/00_操作手册.md').write_text('Changed source for same version', encoding='utf-8')
        syncer.git(self.source, 'add', '.')
        syncer.git(self.source, 'commit', '-m', 'Changed source')
        syncer.git(self.source, 'tag', '-f', '0.58')
        with self.assertRaisesRegex(ValueError, 'different provenance'):
            self.sync()
        self.assertEqual(syncer.git(self.public, 'rev-parse', 'refs/tags/0.58').stdout, first_tag)


if __name__ == '__main__':
    unittest.main()
