"""Update the latest stable release and its web shortcut. Leave older folders alone."""
import hashlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import quote

from release_assets import checked_asset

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


def upload_release(release, assets):
    tag = release['tag_name']
    notes = release['body'] or f'### Annotation Reviewer {tag}'
    notes = re.sub(r' ?Use \*\*SHA256SUMS\.txt\*\* to verify the downloads\.', '', notes)
    with tempfile.TemporaryDirectory() as temp:
        patterns = [arg for name in assets for arg in ('--pattern', name)]
        subprocess.run(['gh', 'release', 'download', tag, '--dir', temp, *patterns], check=True)
        for name, asset in assets.items():
            with (Path(temp) / name).open('rb') as f:
                if 'sha256:' + hashlib.file_digest(f, 'sha256').hexdigest() != asset['digest']:
                    raise ValueError('GitHub asset digest mismatch: ' + name)
            notes = notes.replace(asset['browser_download_url'],
                                  f'{FILES}{quote(tag)}/{quote(name)}/download')
        (Path(temp) / 'README.md').write_text(notes.strip() + '\n', encoding='utf-8')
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
