"""Update the latest stable release and its web shortcut. Leave older folders alone."""
import hashlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import quote

from release_assets import checked_asset, download_sections, platform_archive

ROOT = '/home/frs/project/annotation-reviewer'
WEB = '/home/project-web/annotation-reviewer/htdocs/latest/'
FILES = 'https://sourceforge.net/projects/annotation-reviewer/files/'
SAFE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._+-]*')


def selected(name):
    return bool(SAFE.fullmatch(name) and
                (checked_asset(name) or name == 'REASSEMBLE_SPLIT_ARCHIVES.txt'))


def api(path):
    return json.loads(subprocess.check_output(['gh', 'api', 'repos/{owner}/{repo}/releases' + path]))


def upload(temp, server, folder, document):
    host = os.environ['SF_USER'] + '@' + server
    # FRS can discard --delay-updates files without reporting a nonzero exit.
    subprocess.run(['rsync', '-rci', '--chmod=F644,D755', temp + '/',
                    f'{host}:{folder}'], check=True)
    expected = {p.name for p in Path(temp).iterdir()}
    batch = f'cd {folder}\nls -1\nget {document} received\n'
    output = subprocess.check_output(['sftp', '-q', '-b', '-', host], cwd=temp,
                                     text=True, input=batch)
    if not expected.issubset(output.splitlines()):
        raise RuntimeError(f'Incomplete upload to {server}:{folder}')
    if (Path(temp) / 'received').read_bytes() != (Path(temp) / document).read_bytes():
        raise RuntimeError(f'Remote {document} differs from the uploaded copy')


def mirror_notes(tag, assets):
    # Only describe files on this mirror. Release prose can contain repository links and build history.
    notes = [f'### Annotation Reviewer {tag}', '',
             'Review and edit video annotations and track objects semi-automatically.']
    if any(platform_archive(name) for name in assets):
        intel = 'amd64' if any('-macos-amd64-' in name for name in assets) else 'Intel'
        notes.extend(('', '#### Choose a build', '',
                      '- Windows: choose CPU, or CUDA for inference on an NVIDIA GPU.',
                      f'- macOS: choose **{intel}** for an Intel Mac or **arm64** for Apple silicon.',
                      '- Linux: choose the Linux CPU build.'))
    if 'REASSEMBLE_SPLIT_ARCHIVES.txt' in assets:
        notes.extend(('', 'For a split archive, download every part and see **REASSEMBLE_SPLIT_ARCHIVES.txt**.'))
    notes.extend(download_sections(assets, lambda name: f'{FILES}{quote(tag)}/{quote(name)}/download'))
    notes.extend(('', 'Original software: AGPL-3.0-only. Documentation: CC BY 4.0. '
                  'See THIRD_PARTY_NOTICES.md in the application folder for third-party licenses.'))
    return '\n'.join(notes) + '\n'


def upload_release(release, assets):
    tag = release['tag_name']
    with tempfile.TemporaryDirectory() as temp:
        patterns = [arg for name in assets for arg in ('--pattern', name)]
        subprocess.run(['gh', 'release', 'download', tag, '--dir', temp, *patterns], check=True)
        for name, asset in assets.items():
            with (Path(temp) / name).open('rb') as f:
                if 'sha256:' + hashlib.file_digest(f, 'sha256').hexdigest() != asset['digest']:
                    raise ValueError('GitHub asset digest mismatch: ' + name)
        (Path(temp) / 'README.md').write_text(mirror_notes(tag, assets), encoding='utf-8')
        upload(temp, 'frs.sourceforge.net', f'{ROOT}/{tag}/', 'README.md')


def publish_redirect(tag):
    url = f'{FILES}{quote(tag)}/'
    page = f'''<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta http-equiv="refresh" content="0; url={url}">
<title>Annotation Reviewer {tag} downloads</title>
<p><a href="{url}">Browse Annotation Reviewer {tag} files</a></p>
<p><a href="{FILES}">All versions</a></p>
</html>
'''
    with tempfile.TemporaryDirectory() as temp:
        (Path(temp) / 'index.html').write_text(page, encoding='utf-8')
        upload(temp, 'web.sourceforge.net', WEB, 'index.html')


def mirror():
    release = api('/latest')
    tag = release['tag_name']
    if not SAFE.fullmatch(tag) or release['draft'] or release['prerelease']:
        raise ValueError('Expected a published stable release with a portable tag')
    assets = {a['name']: a for a in release['assets'] if selected(a['name'])}
    if not assets:
        raise ValueError(f'No downloadable packages for {tag}')
    print('Mirroring', tag, *sorted(assets), sep='\n', flush=True)
    upload_release(release, assets)
    latest = api('/latest')
    if latest['id'] != release['id'] or latest['updated_at'] != release['updated_at']:
        raise RuntimeError('Release changed during transfer')
    publish_redirect(tag)


if __name__ == '__main__':
    mirror()
