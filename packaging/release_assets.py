"""Build release notes, analysis examples and the geometry wheel from the tagged source."""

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


LICENCE_FILES = ('LICENSE', 'THIRD_PARTY_NOTICES.md', 'LICENSES/CC-BY-4.0.txt')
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
    'tests/test_pose_analysis.py',
    'tests/test_release_demo.py',
    'tests/test_time_evidence.py',
))
BACKEND_CONFIG = 'packaging/analysis_backend/pyproject.toml'
BACKEND_PROJECT = f'{EXAMPLE_PROJECT}/backend'
BACKEND_PACKAGE = f'{BACKEND_PROJECT}/src/ar_analysis_geometry'
BACKEND_MODULES = frozenset((
    'core/__init__.py', 'core/annotation_geometry.py', 'core/camera_geometry.py',
    'core/camera_solution.py', 'core/markers.py', 'core/pose_analysis.py', 'core/metric_footprint.py',
    'core/pose_layout.py', 'core/trajectory_analysis.py',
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
TUTORIAL_ARCHIVE = 'LightStudy.zip'
TUTORIAL_VIDEOS = (
    '- [English video tutorial on YouTube](https://www.youtube.com/playlist?list=PLC6HEy3K8YdA)',
    '- [Chinese video tutorial on YouTube · 中文教程](https://www.youtube.com/playlist?list=PLF9Sxh-xSPu4)',
)
BACKEND_WHEEL = re.compile(r'ar_analysis_geometry-[0-9]+(?:\.[0-9]+)*\+g[0-9a-f]{12}-py3-none-any\.whl\Z')


MANUAL_PDF = re.compile(r'AnnotationReviewer_UserDocumentation_([0-9]{8})_(en|zh|zh[-_]cn)\.pdf\Z')
DATED_LEGACY_MANUAL_PDF = re.compile(
    r'Annotation\.Reviewer\.User\.Documentation\.(Chinese|English)\.version\.([0-9]{8})\.pdf\Z')
MANUAL_LANGUAGES = {'en': 'English', 'zh': 'Chinese'}
LEGACY_MANUAL_PDFS = {'AnnotationReviewer-Manual-en.pdf': 'English',
                      'AnnotationReviewer-Manual-zh.pdf': 'Chinese'}


def manual_pdf_label(name):
    match = MANUAL_PDF.fullmatch(name)
    if match:
        date, language = match.groups()
        if language in ('zh-cn', 'zh_cn'):
            return f'Chinese user manual (PDF, Chinese UI, {date})'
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
    return bool(platform_archive(name) or name in (EXAMPLE_ARCHIVE, TUTORIAL_ARCHIVE) or
                BACKEND_WHEEL.fullmatch(name) or manual_pdf_label(name))


def download_sections(assets, url):
    notes = []
    pdfs = []
    for name in sorted(assets, reverse=True):
        label = manual_pdf_label(name)
        if label:
            pdfs.append(f'- [{label}]({url(name)})')
    if pdfs:
        notes.extend(('', '#### Offline PDFs', '', *pdfs))
    notes.extend(('', '#### Tutorials', '', *TUTORIAL_VIDEOS))
    if TUTORIAL_ARCHIVE in assets:
        notes.append(f'- [Chapter 9 tutorial files (LightStudy.zip)]({url(TUTORIAL_ARCHIVE)})')
    if EXAMPLE_ARCHIVE in assets or any(BACKEND_WHEEL.fullmatch(name) for name in assets):
        notes.extend(('', '#### Analysis and statistics example', ''))
        if EXAMPLE_ARCHIVE in assets:
            notes.append(f'- [Example project and backend source (ZIP)]({url(EXAMPLE_ARCHIVE)})')
        for name in sorted(assets):
            if BACKEND_WHEEL.fullmatch(name):
                notes.append(f'- [Installable backend (wheel)]({url(name)})')
    return notes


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
    notes.extend(download_sections(assets, lambda name: f'{home}/releases/download/{ref}/{quote(name)}'))
    notes.extend((
        '',
        f'Original software [AGPL-3.0-only]({home}/blob/{ref}/LICENSE). Documentation [CC BY 4.0]({home}/blob/{ref}/LICENSES/CC-BY-4.0.txt). [Third-party notices]({home}/blob/{ref}/THIRD_PARTY_NOTICES.md).',
        '',
        '#### Choose a build',
        '',
        'Every build includes the review and editing tools. Choose an edition for your inference hardware.',
        '',
        '- Windows CUDA supports NVIDIA GPU and CPU inference.',
        '- Windows CPU and Linux CPU use CPU inference. Choose Windows CPU if you do not have an NVIDIA GPU.',
        '- On macOS, choose **Intel** for an Intel Mac or **arm64** for Apple silicon. Compatible Macs can use Metal (MPS).',
        '',
    ))
    if not any('.part-' in name for name in assets):
        notes = [line for line in notes if 'REASSEMBLE_SPLIT_ARCHIVES' not in line]
    if not any(platform_archive(name) for name in assets):
        notes = notes[:notes.index('#### Choose a build')]
        notes = [line.removeprefix('Download the archive for your platform. ') for line in notes]
    return '\n'.join(notes)


def run(args, cwd=None, env=None, check=True):
    result = subprocess.run(args, cwd=cwd, env=env, capture_output=True)
    if check and result.returncode:
        raise RuntimeError(result.stderr.decode('utf-8', errors='replace').strip())
    return result


def git(folder, *args, check=True):
    return run(['git', '-C', str(folder), *args], check=check)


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


def analysis_files(source, commit):
    files = analysis_backend_files(source, commit)
    allowed = PUBLIC_EXAMPLE_FILES | EXAMPLE_NOTICES | set(LICENCE_FILES)
    for name, blob in tracked_files(source, commit, EXAMPLE_PROJECT, *LICENCE_FILES):
        if name in allowed:
            files[name] = git(source, 'cat-file', 'blob', blob).stdout
    if f'{UTILS}/backend.py' in files and f'{BACKEND_PACKAGE}/_release.json' in files:
        sources = {name: git(source, 'cat-file', 'blob', blob).stdout
                   for name, blob in tracked_files(source, commit, *SHARED_MODULES)}
        helpers = {path: data for path, data in files.items() if path.startswith(UTILS + '/')
                   and path.endswith('.py') and path not in SHARED_MODULES.values()}
        version = json.loads(files[f'{BACKEND_PACKAGE}/_release.json'])['version'].split('+')[0]
        for path, data in standalone_utils(sources, helpers, version).items():
            if files.get(path) != data:
                raise ValueError(f'Stale analysis utility {path}. Run python packaging/refresh_analysis_utils.py')
    return files


def verify_analysis_example(files, *, wheel=None):
    """Require the public source package and example to pass in isolation before publication."""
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
                            'import ar_analysis_geometry.core.annotation_geometry, ar_analysis_geometry.core.pose_analysis, ar_analysis_geometry.media.analysis_clock'],
                           cwd=root, env=env, check=True)


def backend_wheel_name(files):
    release = json.loads(files[f'{BACKEND_PACKAGE}/_release.json'])
    name = f"ar_analysis_geometry-{release['version']}-py3-none-any.whl"
    if not BACKEND_WHEEL.fullmatch(name):
        raise ValueError(f'Unsupported wheel filename: {name}')
    return name


def verify_example(folder, files):
    """Check the example and wheel against the selected source commit."""
    prefix = EXAMPLE_PROJECT + '/'
    example = {'analysis_example/' + path.removeprefix(prefix): files[path]
               for path in example_files(files)}
    with ZipFile(folder / EXAMPLE_ARCHIVE) as archive:
        if sorted(archive.namelist()) != sorted(example):
            raise ValueError('Example archive differs from the public file list.')
        if any(archive.read(name) != content for name, content in example.items()):
            raise ValueError('Example archive differs from the tagged source.')


def verify_wheel(folder, files):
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


def build_analysis_assets(source, commit, output, *, component='both'):
    """Package the versioned public example without using untracked worktree files."""
    files = analysis_files(source, commit)
    names = PUBLIC_EXAMPLE_FILES | PUBLIC_BACKEND_FILES
    if not names.issubset(files):
        raise ValueError(f'Missing public analysis files: {sorted(names - files.keys())}')
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    wheel = output / backend_wheel_name(files)
    zip_path = output / EXAMPLE_ARCHIVE
    paths = []
    if component in ('wheel', 'both'):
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
        verify_wheel(output, files)
        paths.append(wheel)
    if component in ('example', 'both'):
        with ZipFile(zip_path, 'w') as archive:
            for name in sorted(example_files(files)):
                entry = ZipInfo(name.removeprefix('examples/'))
                archive.writestr(entry, files[name], compress_type=ZIP_DEFLATED)
        verify_example(output, files)
        paths.insert(0, zip_path)
    verify_analysis_example(files, wheel=wheel if wheel in paths else None)
    return paths
