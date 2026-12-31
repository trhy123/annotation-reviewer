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


def sftp(*commands):
    batch = '\n'.join(['cd ' + ROOT, *commands, ''])
    host = os.environ['SF_USER'] + '@frs.sourceforge.net'
    output = subprocess.check_output(['sftp', '-q', '-b', '-', host], text=True, input=batch)
    return {line for line in output.splitlines() if line and not line.startswith('sftp> ')}


def upload(temp, destination):
    subprocess.run(['rsync', '-rci', '--chmod=F644,D755', '--delay-updates', temp + '/',
                    os.environ['SF_USER'] + '@' + destination], check=True)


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
        upload(temp, f'frs.sourceforge.net:{ROOT}/{tag}/')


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
        upload(temp, 'web.sourceforge.net:' + WEB)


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
    current = sftp('cd ' + tag, 'ls -1')
    latest = api('/latest')
    if (not assets.keys() <= current or 'README.md' not in current or latest['id'] != release['id']
            or latest['updated_at'] != release['updated_at']):
        raise RuntimeError('Incomplete upload or release changed during transfer')
    publish_redirect(tag)


if __name__ == '__main__':
    mirror()
