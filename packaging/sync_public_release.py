"""Copy documentation and verified release attachments to the public trial channel."""

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tempfile
import tomllib
import venv
from urllib.parse import quote
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


SOURCE_REPOSITORY = 'trhy123/annotation-reviewer'
PUBLIC_REPOSITORY = 'trhy123/annotation-reviewer-release'
DESCRIPTION_PREFIX = '动物行为标注审阅与编辑工具 Annotation Reviewer 在开放源代码之前的试用通道'
LICENCE_FILES = ('LICENSE', 'THIRD_PARTY_NOTICES.md', 'LICENSES/CC-BY-4.0.txt')
PUBLIC_FILES = ('README.md', 'README_zh.md', 'release-manifest.json', *LICENCE_FILES)
EXAMPLE_PROJECT = 'examples/analysis_example'
PUBLIC_EXAMPLE_FILES = frozenset(f'{EXAMPLE_PROJECT}/{name}' for name in (
    '.gitignore',
    'README.md',
    'README_zh.md',
    'ANALYSIS_GUIDE.md',
    'ANALYSIS_GUIDE_zh.md',
    'requirements.txt',
    'boutlist.csv',
    'analysis_config.json',
    'generate_demo.py',
    'demo_geometry.py',
    'analyze_samples.py',
    'aggregate_statistics.py',
    'run_all.bat',
    'run_analysis.bat',
    'run_statistics.bat',
    'utils/__init__.py',
    'utils/backend.py',
    'utils/demo_io.py',
    'utils/readers.py',
    'utils/preprocessing.py',
    'utils/movement.py',
    'utils/spatial.py',
    'utils/direction.py',
    'utils/qc.py',
    'utils/runtime.py',
    'tests/test_core.py',
    'tests/test_release_demo.py',
    'tests/test_time_evidence.py',
))
BACKEND_CONFIG = 'packaging/analysis_backend/pyproject.toml'
LEGACY_EXAMPLE_FILES = {
    f'{EXAMPLE_PROJECT}/IMPLEMENTATION_STATUS.md',
}
BACKEND_PROJECT = f'{EXAMPLE_PROJECT}/backend'
BACKEND_PACKAGE = f'{BACKEND_PROJECT}/src/ar_analysis_geometry'
BACKEND_MODULES = frozenset((
    'core/__init__.py', 'core/annotation_geometry.py', 'core/camera_geometry.py',
    'core/camera_solution.py', 'core/markers.py', 'core/metric_footprint.py',
    'core/migration_rows.py', 'core/scale_binding.py', 'core/scale_calibration.py',
    'media/__init__.py', 'media/analysis_clock.py',
))
UTILS = f'{EXAMPLE_PROJECT}/utils'
SHARED_MODULES = {name: f'{UTILS}/{PurePosixPath(name).name}' for name in BACKEND_MODULES
                  if not name.endswith('/__init__.py')}
PUBLIC_EXAMPLE_FILES |= frozenset((*SHARED_MODULES.values(), f'{UTILS}/_release.json'))
PUBLIC_BACKEND_FILES = frozenset((
    f'{BACKEND_PROJECT}/pyproject.toml',
    f'{BACKEND_PACKAGE}/__init__.py',
    f'{BACKEND_PACKAGE}/_release.json',
    *(f'{BACKEND_PACKAGE}/{name}' for name in BACKEND_MODULES),
))
MANUAL_ZH = 'docs/zh/00_操作手册.md'
MANUAL_EN = 'docs/en/00_Annotation_Reviewer_User_Manual.md'
ARCHIVE_NAME = re.compile(r'AnnotationReviewer-[A-Za-z0-9_.+-]+\.(?:zip|7z)(?:\.part-[0-9]+)?\Z')

EXAMPLE_ARCHIVE = 'AnnotationReviewer-analysis-example.zip'
BACKEND_WHEEL = re.compile(r'ar_analysis_geometry-[0-9]+(?:\.[0-9]+)*\+g[0-9a-f]{12}-py3-none-any\.whl\Z')


MANUAL_PDF = re.compile(r'AnnotationReviewer_UserDocumentation_([0-9]{8})_(en|zh)\.pdf\Z')
DATED_LEGACY_MANUAL_PDF = re.compile(
    r'Annotation\.Reviewer\.User\.Documentation\.(Chinese|English)\.version\.([0-9]{8})\.pdf\Z')
MANUAL_LANGUAGES = {'en': 'English', 'zh': 'Chinese'}
LEGACY_MANUAL_PDFS = {'AnnotationReviewer-Manual-en.pdf': 'English',
                      'AnnotationReviewer-Manual-zh.pdf': 'Chinese'}


def manual_pdf_label(name):
    match = MANUAL_PDF.fullmatch(name)
    if match:
        date, language = match.groups()
        return f'{MANUAL_LANGUAGES[language]} user manual (PDF, {date})'
    match = DATED_LEGACY_MANUAL_PDF.fullmatch(name)
    if match:
        language, date = match.groups()
        return f'{language} user manual (PDF, {date})'
    if name in LEGACY_MANUAL_PDFS:
        return f'{LEGACY_MANUAL_PDFS[name]} user manual (PDF)'
    return None


def platform_archive(name):
    return bool(ARCHIVE_NAME.fullmatch(name) and name.split('.part-', 1)[0] != EXAMPLE_ARCHIVE)


def checked_asset(name):
    return bool(platform_archive(name) or name == EXAMPLE_ARCHIVE or
                BACKEND_WHEEL.fullmatch(name) or manual_pdf_label(name))


def release_notes(repository, tag, assets, *, prerelease=False):
    assets = tuple(assets)
    ref = quote(tag, safe='')
    home = f'https://github.com/{repository}'
    version = 'pre-release' if prerelease else 'release'
    notes = [
        f'### Annotation Reviewer {tag} {version}',
        '',
        'Download the archive for your platform. Use **SHA256SUMS.txt** to verify the downloads.',
        'For a split archive, download every part and see **REASSEMBLE_SPLIT_ARCHIVES.txt**.',
        '',
        '#### Versioned manuals in Markdown',
        '',
        f'- [English manual]({home}/blob/{ref}/{MANUAL_EN})',
        f'- [Chinese manual]({home}/blob/{ref}/{MANUAL_ZH})',
    ]
    pdfs = []
    for name in sorted(assets, reverse=True):
        label = manual_pdf_label(name)
        if label:
            pdfs.append(f'- [{label}]({home}/releases/download/{ref}/{name})')
    if pdfs:
        notes.extend(('', '#### Offline PDFs', '', *pdfs))
    if EXAMPLE_ARCHIVE in assets:
        notes.extend((
            '', '#### Analysis and statistics example', '',
            f'- [Example project and backend source (ZIP)]({home}/releases/download/{ref}/{EXAMPLE_ARCHIVE})',
        ))
        for name in sorted(assets):
            if BACKEND_WHEEL.fullmatch(name):
                notes.append(f'- [Installable backend (wheel)]({home}/releases/download/{ref}/{quote(name)})')
    notes.extend((
        '',
        '#### Choose a build',
        '',
        'Every build includes the review and editing tools. Choose an edition for your inference hardware.',
        '',
        '- Windows CUDA supports NVIDIA GPU and CPU inference.',
        '- Windows CPU and Linux CPU use CPU inference. Choose Windows CPU if you do not have an NVIDIA GPU.',
        '- Native macOS builds can use Metal (MPS) on compatible hardware.',
        '',
    ))
    return '\n'.join(notes)


def run(args, cwd=None, env=None, check=True):
    result = subprocess.run(args, cwd=cwd, env=env, capture_output=True)
    if check and result.returncode:
        raise RuntimeError(result.stderr.decode('utf-8', errors='replace').strip())
    return result


def git(folder, *args, check=True):
    return run(['git', '-C', str(folder), *args], check=check)


def gh(public, *args, check=True):
    token = os.environ.get('PUBLIC_RELEASE_TOKEN' if public else 'SOURCE_TOKEN', '')
    if not token:
        raise RuntimeError('Set PUBLIC_RELEASE_TOKEN and SOURCE_TOKEN before syncing.')
    return run(['gh', *args], env=dict(os.environ, GH_TOKEN=token), check=check)


def api(public, endpoint, allow_missing=False):
    result = gh(public, 'api', endpoint, check=False)
    if result.returncode:
        error = result.stderr.decode('utf-8', errors='replace')
        if allow_missing and '(HTTP 404)' in error:
            return None
        raise RuntimeError(error.strip())
    return json.loads(result.stdout)


def tracked_files(folder, ref, *paths):
    output = git(folder, 'ls-tree', '-r', '-z', ref, '--', *paths).stdout
    for record in output.split(b'\0'):
        if record:
            header, name = record.split(b'\t', 1)
            mode, kind, blob = header.decode('ascii').split()
            name = name.decode('utf-8')
            path = PurePosixPath(name)
            if mode not in ('100644', '100755') or kind != 'blob':
                raise ValueError(f'Refusing symlink/submodule: {name}')
            if path.is_absolute() or '..' in path.parts or '\\' in name or '.git' in path.parts:
                raise ValueError(f'Unsafe document path: {name}')
            yield name, blob


EXAMPLE_NOTICES = frozenset(f'{EXAMPLE_PROJECT}/{name}' for name in LICENCE_FILES)


def example_files(files):
    # Preserve the old asset list when verifying a tag from before licensing.
    return PUBLIC_EXAMPLE_FILES | EXAMPLE_NOTICES.intersection(files)


def public_path(name):
    # Accept previously published files here so write_documents can remove them.
    return (name in PUBLIC_FILES or name in EXAMPLE_NOTICES or name in PUBLIC_EXAMPLE_FILES or name in LEGACY_EXAMPLE_FILES or
            name in PUBLIC_BACKEND_FILES or name in ('ARCHITECTURE.md','translations/ui_text.csv','translations/zh_CN.json') or name.startswith('docs/') or
            (name.startswith('packaging/') and PurePosixPath(name).suffix.lower() in ('.ico', '.png')))


def check_public_tree(folder, ref='HEAD'):
    for name, _ in tracked_files(folder, ref):
        if not public_path(name):
            raise ValueError(f'Unexpected file in public repository: {name}')


def description(source_description):
    suffix = (source_description or '').strip()
    return DESCRIPTION_PREFIX + ('。' + suffix if suffix else '')


def standalone_utils(sources, helpers, version):
    """Flatten only reviewed modules, preserving relative imports and provenance."""
    files = dict(helpers)
    for name, dest in SHARED_MODULES.items():
        files[dest] = re.sub(rb'^([ \t]*from )(core|media)\.?([a-z_]*)(?= )',
                             rb'\1.\3', sources[name], flags=re.MULTILINE)
    digests = {PurePosixPath(name).name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
    release = dict(version=version, api_version=2, layout='utils', files=digests,
                   sha256=hashlib.sha256(json.dumps(digests, sort_keys=True).encode()).hexdigest())
    files[f'{UTILS}/_release.json'] = (json.dumps(release, indent=2, sort_keys=True) + '\n').encode()
    return files


def analysis_backend_files(source, commit):
    """Build the wheel source tree from an exact whitelist of tracked geometry modules."""
    templates = dict(tracked_files(source, commit, BACKEND_CONFIG))
    if not templates:
        return {}
    project = git(source, 'cat-file', 'blob', templates[BACKEND_CONFIG]).stdout
    spec = tomllib.loads(project.decode('utf-8'))
    modules = spec['tool']['ar-analysis-geometry']['modules']
    if len(modules) != len(BACKEND_MODULES) or set(modules) != BACKEND_MODULES:
        raise ValueError('Review the public geometry allowlist before changing the backend modules.')
    sources = dict(tracked_files(source, commit, *modules))
    if sources.keys() != BACKEND_MODULES:
        raise ValueError(f'Missing allowlisted geometry modules: {sorted(BACKEND_MODULES - sources.keys())}')
    base_version = spec['project']['version']
    version = f'{base_version}+g{commit[:12]}'
    # Keep wheel builds from different Reviewer commits distinguishable by pip.
    project, count = re.subn(rb'(?m)^version = "[^"]+"$', f'version = "{version}"'.encode(), project)
    if count != 1:
        raise ValueError('Expected a single project version in the backend template.')
    files = {f'{BACKEND_PROJECT}/pyproject.toml': project,
             f'{BACKEND_PACKAGE}/__init__.py': b'"""Annotation Reviewer saved analysis geometry."""\n'}
    original, packaged = {}, {}
    for name, blob in sources.items():
        raw = git(source, 'cat-file', 'blob', blob).stdout
        # Only the package name changes. Source and wheel retain identical numerical code.
        content = re.sub(rb'^([ \t]*from )(core|media)(?=[. ])',
                         rb'\1ar_analysis_geometry.\2', raw, flags=re.MULTILINE)
        files[f'{BACKEND_PACKAGE}/{name}'] = content
        original[name] = hashlib.sha256(raw).hexdigest()
        packaged[name] = hashlib.sha256(content).hexdigest()
    release = dict(version=version, api_version=2, layout='installed_package',
                   source_commit=commit, source_files=original, files=packaged,
                   sha256=hashlib.sha256(json.dumps(packaged, sort_keys=True).encode()).hexdigest())
    files[f'{BACKEND_PACKAGE}/_release.json'] = (json.dumps(release, indent=2, sort_keys=True) + '\n').encode()
    return files


def documents(source, commit, ref, tag, source_description):
    files = analysis_backend_files(source, commit)
    for name, blob in tracked_files(source, commit, 'docs', 'README.md', 'README_zh.md', *LICENCE_FILES, 'packaging', 'translations/zh_CN.json', 'examples/analysis_example'):
        if not public_path(name) or PurePosixPath(name).name.casefold() == 'architecture.md':
            continue
        if name.startswith('packaging/') and PurePosixPath(name).suffix.lower() not in ('.ico', '.png'):
            continue
        content = git(source, 'cat-file', 'blob', blob).stdout
        if name.endswith('.md'):
            # Maintainer-only documents are excluded, including their index links.
            content = re.sub(r'^.*ARCHITECTURE\.md.*(?:\n|$)', '', content.decode('utf-8-sig'), flags=re.MULTILINE).encode('utf-8')
        if len(content) >= 100 * 1024 * 1024:
            raise ValueError(f'Document is too large for Git; attach it to a Release: {name}')
        files[name] = content
    if f'{UTILS}/backend.py' in files and f'{BACKEND_PACKAGE}/_release.json' in files:
        sources = {name: git(source, 'cat-file', 'blob', blob).stdout
                   for name, blob in tracked_files(source, commit, *SHARED_MODULES)}
        helpers = {path: data for path, data in files.items() if path.startswith(UTILS + '/')
                   and path.endswith('.py') and path not in SHARED_MODULES.values()}
        version = json.loads(files[f'{BACKEND_PACKAGE}/_release.json'])['version'].split('+')[0]
        for path, data in standalone_utils(sources, helpers, version).items():
            if files.get(path) != data:
                raise ValueError(f'Stale analysis utility {path}. Run python packaging/refresh_analysis_utils.py')
    source_readme = files.pop('README.md', None)
    chinese_readme = files.pop('README_zh.md', None)
    if source_readme is None or chinese_readme is None or MANUAL_ZH not in files or MANUAL_EN not in files:
        raise ValueError('The selected source revision needs both READMEs and manuals in docs/en and docs/zh.')
    readme = f'''Annotation Reviewer trial downloads and documentation.

- [Download the application](https://github.com/{PUBLIC_REPOSITORY}/releases)
- [English user manual]({MANUAL_EN})
- [中文操作手册]({MANUAL_ZH})

Choose a release and platform in Releases. Offline manual PDFs are attached to releases when available.
Verify platform archives with SHA256SUMS.txt from the same release. Download every part of a split archive and follow its reassembly instructions.
Version tags retain the matching documentation and public analysis example. Releases that include the standalone analysis project link to its example ZIP and backend wheel. See the [analysis example](examples/analysis_example/README.md) for synthetic inputs and installation.

This repository distributes trial builds and documentation; the application source repository is not yet public.
'''
    example_readme_zh = f'{EXAMPLE_PROJECT}/README_zh.md'
    if example_readme_zh not in files:
        example_readme_zh = f'{EXAMPLE_PROJECT}/README.md'
    readme_zh = f'''{description(source_description)}。

- [下载程序](https://github.com/{PUBLIC_REPOSITORY}/releases)
- [查看用户操作手册 (中文)]({MANUAL_ZH})
- [View user manual (English)]({MANUAL_EN})

请在 Releases 中选择版本和平台下载。离线用户文档 PDF 也在 Release 的附件中。
使用同一版本的 `SHA256SUMS.txt` 校验平台压缩包；分卷包请同时下载该版本的重组说明。
各版本标签保留对应版本的文档和公开分析示例。随附独立分析项目的发行版会提供示例 ZIP 和后端 wheel。[公开分析示例]({example_readme_zh})提供安装步骤和合成样本的核对方法。

此仓库用于提供试用程序和文档，源代码仓库尚未开放。
'''
    files['README.md'] = readme.encode('utf-8') + b'\n---\n\n' + source_readme
    files['README_zh.md'] = readme_zh.encode('utf-8') + b'\n---\n\n' + chinese_readme
    files['release-manifest.json'] = (json.dumps({
        'source_commit': commit, 'source_ref': ref, 'release_tag': tag or None,
    }, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
    return files


def verify_analysis_example(files, *, wheel=None):
    """Require the public source package and example to pass in isolation before syncing."""
    if f'{BACKEND_PROJECT}/pyproject.toml' not in files:
        return  # releases before the analysis backend was introduced
    prefix = f'{EXAMPLE_PROJECT}/'
    with tempfile.TemporaryDirectory(prefix='ar-public-analysis-') as tmp:
        root = Path(tmp)
        example = root / 'analysis_example'
        for name, content in files.items():
            if name in PUBLIC_EXAMPLE_FILES or name in EXAMPLE_NOTICES:
                path = example / name.removeprefix(prefix)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
        environment = root / 'venv'
        venv.EnvBuilder(with_pip=True).create(environment)
        python = environment / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
        env = {key: value for key, value in os.environ.items() if key != 'PYTHONPATH'}
        subprocess.run([str(python), '-m', 'pip', 'install', '--disable-pip-version-check',
                        '-r', 'requirements.txt'],
                       cwd=example, env=env, check=True)
        subprocess.run([str(python), '-m', 'pytest', '-q'], cwd=example, env=env, check=True)
        if wheel is not None:
            subprocess.run([str(python), '-m', 'pip', 'install', '--no-deps', str(Path(wheel).resolve())],
                           cwd=root, env=env, check=True)
            subprocess.run([str(python), '-I', '-c',
                            'import ar_analysis_geometry.core.annotation_geometry, ar_analysis_geometry.media.analysis_clock'],
                           cwd=root, env=env, check=True)


def backend_wheel_name(files):
    release = json.loads(files[f'{BACKEND_PACKAGE}/_release.json'])
    name = f"ar_analysis_geometry-{release['version']}-py3-none-any.whl"
    if not BACKEND_WHEEL.fullmatch(name):
        raise ValueError(f'Unsupported wheel filename: {name}')
    return name


def verify_analysis_assets(folder, files):
    """Only mirror the released example and backend generated from the selected source commit."""
    prefix = EXAMPLE_PROJECT + '/'
    example = {'analysis_example/' + path.removeprefix(prefix): files[path]
               for path in example_files(files)}
    with ZipFile(folder / EXAMPLE_ARCHIVE) as archive:
        if sorted(archive.namelist()) != sorted(example):
            raise ValueError('Example archive differs from the public file list.')
        if any(archive.read(name) != content for name, content in example.items()):
            raise ValueError('Example archive differs from the tagged source.')

    wheel_name = backend_wheel_name(files)
    dist = wheel_name.removesuffix('-py3-none-any.whl') + '.dist-info'
    prefix = f'{BACKEND_PROJECT}/src/'
    package = {path.removeprefix(prefix): files[path]
               for path in PUBLIC_BACKEND_FILES if path.startswith(prefix)}
    allowed = set(package) | {f'{dist}/{name}' for name in ('METADATA', 'WHEEL', 'RECORD', 'top_level.txt')}
    if 'LICENSE' in files:
        allowed.add(f'{dist}/licenses/LICENSE')
    with ZipFile(folder / wheel_name) as wheel:
        if 'LICENSE' in files and wheel.read(f'{dist}/licenses/LICENSE') != files['LICENSE']:
            raise ValueError('Backend wheel licence differs from the tagged source.')
        names = wheel.namelist()
        if len(names) != len(set(names)) or set(names) != allowed:
            raise ValueError('Backend wheel differs from the public file list.')
        if any(wheel.read(name) != content for name, content in package.items()):
            raise ValueError('Backend wheel differs from the tagged source.')


def build_analysis_assets(source, commit, output):
    """Package the versioned public example without using untracked worktree files."""
    files = documents(source, commit, commit, '', None)
    names = PUBLIC_EXAMPLE_FILES | PUBLIC_BACKEND_FILES
    if not names.issubset(files):
        raise ValueError(f'Missing public analysis files: {sorted(names - files.keys())}')
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    wheel = output / backend_wheel_name(files)
    zip_path = output / EXAMPLE_ARCHIVE
    with tempfile.TemporaryDirectory(prefix='ar-backend-build-') as tmp:
        backend = Path(tmp) / 'backend'
        for name in PUBLIC_BACKEND_FILES:
            path = backend / name.removeprefix(f'{BACKEND_PROJECT}/')
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(files[name])
        if 'LICENSE' in files:
            (backend / 'LICENSE').write_bytes(files['LICENSE'])
        timestamp = git(source, 'show', '-s', '--format=%ct', commit).stdout.decode().strip()
        subprocess.run([sys.executable, '-m', 'pip', 'wheel', '--disable-pip-version-check', '--no-deps',
                        str(backend), '--wheel-dir', tmp],
                       env=dict(os.environ, SOURCE_DATE_EPOCH=timestamp), check=True)
        wheel.write_bytes((Path(tmp) / wheel.name).read_bytes())
    with ZipFile(zip_path, 'w') as archive:
        for name in sorted(example_files(files)):
            entry = ZipInfo(name.removeprefix('examples/'))
            archive.writestr(entry, files[name], compress_type=ZIP_DEFLATED)
    verify_analysis_assets(output, files)
    verify_analysis_example(files, wheel=wheel)
    return zip_path, wheel


def write_documents(public, files):
    # Wheel build inputs are not an additional example project.
    files = {name: data for name, data in files.items() if name not in PUBLIC_BACKEND_FILES}
    check_public_tree(public)
    if git(public, 'status', '--porcelain').stdout.strip():
        raise ValueError('The public checkout must be clean before syncing.')
    for name, _ in tracked_files(public, 'HEAD'):
        if name not in files:
            (public / name).unlink()
    for name, content in files.items():
        path = public / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    git(public, 'add', '-A')
    if git(public, 'diff', '--cached', '--quiet', check=False).returncode:
        git(public, 'config', 'user.name', 'github-actions[bot]')
        git(public, 'config', 'user.email', '41898282+github-actions[bot]@users.noreply.github.com')
        git(public, 'commit', '-m', 'Sync public Annotation Reviewer documentation')
    return git(public, 'rev-parse', 'HEAD').stdout.decode().strip()


def file_hash(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def checksums(path):
    result = {}
    for line in path.read_text(encoding='utf-8-sig').splitlines():
        if not line.strip():
            continue
        match = re.fullmatch(r'([0-9a-fA-F]{64}) [ *](.+)', line)
        if not match or not checked_asset(match[2]):
            raise ValueError(f'Invalid SHA256SUMS entry: {line}')
        name = match[2]
        if name in result:
            raise ValueError(f'Duplicate SHA256SUMS entry: {name}')
        result[name] = match[1].lower()
    if not any(platform_archive(name) for name in result):
        raise ValueError('SHA256SUMS.txt contains no archive checksums.')
    return result


def download(public, tag, names, folder):
    folder.mkdir(parents=True, exist_ok=True)
    args = ['release', 'download', tag, '--repo', PUBLIC_REPOSITORY if public else SOURCE_REPOSITORY,
            '--dir', str(folder)]
    for name in names:
        args.extend(['--pattern', name])
    gh(public, *args)


def prepare_assets(release, tag, folder, files):
    assets = {item['name']: item for item in release['assets']
              if checked_asset(item['name']) or
              item['name'] in ('SHA256SUMS.txt', 'REASSEMBLE_SPLIT_ARCHIVES.txt')}
    if 'SHA256SUMS.txt' not in assets or not any(platform_archive(name) for name in assets):
        raise ValueError('Source Release needs platform archives and SHA256SUMS.txt.')
    if any(item['size'] >= 2 * 1024 ** 3 for item in assets.values()):
        raise ValueError('Each GitHub Release attachment must be smaller than 2 GiB.')
    download(False, tag, assets, folder)
    expected = checksums(folder / 'SHA256SUMS.txt')
    analysis = {name for name in assets if name == EXAMPLE_ARCHIVE or BACKEND_WHEEL.fullmatch(name)}
    if PUBLIC_EXAMPLE_FILES.issubset(files) and PUBLIC_BACKEND_FILES.issubset(files):
        if analysis != {EXAMPLE_ARCHIVE, backend_wheel_name(files)}:
            raise ValueError('Source Release needs the tagged example ZIP and backend wheel.')
    elif analysis:
        raise ValueError('The tagged source does not describe these analysis assets.')
    archives = {name for name in assets if platform_archive(name)}
    if not (archives | analysis).issubset(expected) or not set(expected).issubset(assets):
        raise ValueError('SHA256SUMS.txt must exactly cover the archives and wheel, and refer to existing manual PDFs.')
    hashes = {}
    for name, item in assets.items():
        # A release can retain older PDFs that are outside its current manifest.
        if name not in expected and manual_pdf_label(name):
            continue
        path = folder / name
        digest = file_hash(path)
        if path.stat().st_size != item['size']:
            raise ValueError(f'Attachment size changed: {name}')
        if name in expected and digest != expected[name]:
            raise ValueError(f'SHA-256 mismatch: {name}')
        if item.get('digest') and item['digest'] != 'sha256:' + digest:
            raise ValueError(f'GitHub attachment digest mismatch: {name}')
        hashes[name] = digest
    if analysis:
        verify_analysis_assets(folder, files)
    return hashes


def missing_assets(release, tag, hashes, folder):
    existing = {item['name']: item for item in release['assets']} if release else {}
    missing = []
    for name, digest in hashes.items():
        item = existing.get(name)
        if item is None:
            missing.append(name)
            continue
        actual = item.get('digest')
        if not actual:
            download(True, tag, [name], folder)
            actual = 'sha256:' + file_hash(folder / name)
        if actual != 'sha256:' + digest:
            raise ValueError(f'Existing public attachment differs; use a new version tag: {name}')
    if release and missing and (not release['draft'] or release.get('immutable')):
        raise ValueError('Only a draft Release may receive missing attachments; use a new version tag.')
    return missing


def existing_tag(public, tag, commit):
    result = git(public, 'rev-parse', '--verify', '--quiet', f'refs/tags/{tag}^{{commit}}', check=False)
    if result.returncode:
        return None
    public_commit = result.stdout.decode().strip()
    check_public_tree(public, public_commit)
    result = git(public, 'show', f'{public_commit}:release-manifest.json', check=False)
    marker = json.loads(result.stdout) if result.returncode == 0 else {}
    if marker.get('source_commit') != commit or marker.get('release_tag') != tag:
        raise ValueError('Public tag already exists with different provenance; it will not be moved.')
    return public_commit


def sync(source, public, tag='', docs_ref='main'):
    source = Path(source).resolve()
    public = Path(public).resolve()
    if source == public or source in public.parents or public in source.parents:
        raise ValueError('Source and public checkouts must be separate directories.')
    source_info = api(False, f'repos/{SOURCE_REPOSITORY}')
    public_info = api(True, f'repos/{PUBLIC_REPOSITORY}')
    if not source_info['private'] or public_info['private'] or public_info['fork']:
        raise ValueError('Expected a private source and an independent public documentation repository.')
    if git(public, 'branch', '--show-current').stdout.decode().strip() != 'main':
        raise ValueError('Check out the public main branch before syncing.')
    check_public_tree(public)
    source_release = None
    if tag:
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.+-]{0,127}', tag) or tag.endswith('.'):
            raise ValueError('Use a release tag containing only letters, numbers, dots, underscores, plus signs and hyphens.')
        ref = 'refs/tags/' + tag
        source_release = api(False, f'repos/{SOURCE_REPOSITORY}/releases/tags/{quote(tag, safe="")}')
        if source_release['draft']:
            raise ValueError('Publish the private source Release before mirroring it.')
    else:
        ref = docs_ref
    commit = git(source, 'rev-parse', '--verify', '--end-of-options', ref + '^{commit}').stdout.decode().strip()
    files = documents(source, commit, ref, tag, source_info.get('description'))
    verify_analysis_example(files)
    public_release = api(True, f'repos/{PUBLIC_REPOSITORY}/releases/tags/{quote(tag, safe="")}',
                         allow_missing=True) if tag else None
    if tag and public_release is None:
        # The tag endpoint only returns published releases; listing also includes accessible drafts.
        pages = json.loads(gh(True, 'api', f'repos/{PUBLIC_REPOSITORY}/releases?per_page=100',
                              '--paginate', '--slurp').stdout)
        public_release = next((release for page in pages for release in page
                               if release['tag_name'] == tag), None)
    public_commit = existing_tag(public, tag, commit) if tag else None
    if public_release and not public_commit:
        raise ValueError('Public Release has no matching documentation tag; refusing to replace it.')
    with tempfile.TemporaryDirectory(prefix='annotation-reviewer-release-') as temp:
        temp = Path(temp)
        hashes = prepare_assets(source_release, tag, temp / 'assets', files) if tag else {}
        missing = missing_assets(public_release, tag, hashes, temp / 'existing') if tag else []
        gh(True, 'api', '--method', 'PATCH', f'repos/{PUBLIC_REPOSITORY}',
           '-f', 'description=' + description(source_info.get('description')))
        if not public_commit:
            public_commit = write_documents(public, files)
            refs = ['HEAD:refs/heads/main']
            if tag:
                git(public, 'tag', tag, public_commit)
                refs.append('refs/tags/' + tag)
            git(public, 'push', '--atomic', 'origin', *refs)
        if tag:
            if not public_release:
                notes = temp / 'release-notes.md'
                notes.write_text(release_notes(PUBLIC_REPOSITORY, tag, hashes,
                                               prerelease=source_release['prerelease']), encoding='utf-8')
                args = ['release', 'create', tag, '--repo', PUBLIC_REPOSITORY, '--verify-tag', '--draft',
                        '--title', source_release['name'] or f'Annotation Reviewer {tag}',
                        '--notes-file', str(notes)]
                if source_release['prerelease']:
                    args.append('--prerelease')
                gh(True, *args)
            if missing:
                gh(True, 'release', 'upload', tag, '--repo', PUBLIC_REPOSITORY,
                   *[str(temp / 'assets' / name) for name in missing])
    url = f'https://github.com/{PUBLIC_REPOSITORY}/releases' if tag else f'https://github.com/{PUBLIC_REPOSITORY}'
    summary = f'Public sync complete: {tag or docs_ref}; source {commit}; public {public_commit}.\n{url}\n'
    if tag:
        summary += f'Verified {len(hashes)} attachments; uploaded {len(missing)}. New releases remain drafts.\n'
    print(summary)
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as stream:
            stream.write(summary)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True)
    parser.add_argument('--public', required=True)
    parser.add_argument('--tag', default=os.environ.get('SYNC_RELEASE_TAG', ''))
    parser.add_argument('--docs-ref', default=os.environ.get('SYNC_DOCS_REF', 'main'))
    args = parser.parse_args()
    sync(args.source, args.public, args.tag.strip(), args.docs_ref.strip() or 'main')


if __name__ == '__main__':
    main()
