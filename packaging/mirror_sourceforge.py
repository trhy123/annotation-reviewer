"""Mirror the latest stable release. GitHub keeps the full history and checksums."""
import hashlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

from release_assets import checked_asset, platform_archive

HOST = os.environ['SF_USER'] + '@frs.sourceforge.net'
ROOT = '/home/frs/project/annotation-reviewer'
SAFE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._+-]*')


def selected(name):
    return bool(SAFE.fullmatch(name) and
                (checked_asset(name) or name == 'REASSEMBLE_SPLIT_ARCHIVES.txt'))


def api(path):
    return json.loads(subprocess.check_output(['gh', 'api', 'repos/{owner}/{repo}/releases' + path]))


def sftp(*commands):
    batch = '\n'.join(['cd ' + ROOT, *commands, ''])
    output = subprocess.check_output(['sftp', '-q', '-b', '-', HOST], text=True, input=batch)
    return {line for line in output.splitlines() if line and not line.startswith('sftp> ')}


def mirror():
    release = api('/latest')
    tag = release['tag_name']
    if not SAFE.fullmatch(tag) or release['draft'] or release['prerelease']:
        raise ValueError('Expected a published stable release with a portable tag')
    assets = {a['name']: a for a in release['assets'] if selected(a['name'])}
    if not assets:
        raise ValueError(f'No downloadable packages for {tag}')
    print('Mirroring', tag, *sorted(assets), sep='\n', flush=True)
    with tempfile.TemporaryDirectory() as temp:
        patterns = [arg for name in assets for arg in ('--pattern', name)]
        subprocess.run(['gh', 'release', 'download', tag, '--dir', temp, *patterns], check=True)
        for name, asset in assets.items():
            with (Path(temp) / name).open('rb') as f:
                if 'sha256:' + hashlib.file_digest(f, 'sha256').hexdigest() != asset['digest']:
                    raise ValueError('GitHub asset digest mismatch: ' + name)
        subprocess.run(['rsync', '-rci', '--chmod=F644,D755', '--delay-updates', temp + '/',
                        f'{HOST}:{ROOT}/{tag}/'], check=True)

    current = sftp('cd ' + tag, 'ls -1')
    latest = api('/latest')
    if (not assets.keys() <= current or latest['id'] != release['id']
            or latest['updated_at'] != release['updated_at']):
        raise RuntimeError('Incomplete upload or release changed during transfer')
    # Retire only complete mirrors of older GitHub releases. Preserve unknown files.
    if not any(platform_archive(n) for n in assets):
        return
    folders = sftp('ls -1')
    for old in api('?per_page=100'):
        version = old['tag_name']
        if (version in (tag, '0.78') or not SAFE.fullmatch(version) or version not in folders
                or not old['published_at'] or old['published_at'] >= release['published_at']):
            continue
        expected = {a['name'] for a in old['assets'] if selected(a['name'])}
        if expected and sftp('cd ' + version, 'ls -1') == expected:
            print('Retiring mirror', version)
            sftp(*(f'rm {version}/{name}' for name in sorted(expected)), 'rmdir ' + version)


if __name__ == '__main__':
    mirror()
