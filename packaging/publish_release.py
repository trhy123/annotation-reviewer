"""Publish one successful component under the release tag's Actions concurrency lock."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from urllib.parse import quote

from build_release import release_suite_name
from release_assets import (BACKEND_WHEEL, EXAMPLE_ARCHIVE, MANUAL_PDF, TUTORIAL_VIDEOS, checked_asset,
                            platform_archive, release_notes)


def gh(*args):
    return subprocess.check_output(['gh', *args], text=True).strip()


def api(path, *args):
    return json.loads(gh('api', 'repos/' + os.environ['GH_REPO'] + '/' + path, *args) or 'null')


def sha(path):
    with path.open('rb') as f:
        return 'sha256:' + hashlib.file_digest(f, 'sha256').hexdigest()


def component(name):
    if BACKEND_WHEEL.fullmatch(name):
        return 'wheel'
    if name == EXAMPLE_ARCHIVE:
        return 'analysis example'
    if m := MANUAL_PDF.fullmatch(name):
        return 'manual ' + m[2].replace('_', '-')
    # Updating an older release should replace its Intel ZIP, not list both names.
    return name.split('.part-', 1)[0].replace('AnnotationReviewer-macos-amd64-native-',
                                             'AnnotationReviewer-macos-Intel-native-', 1)


def checksums(assets):
    lines = []
    for name, asset in sorted(assets.items()):
        if not checked_asset(name):
            continue
        digest = asset.get('digest') or ''
        if not re.fullmatch('sha256:[0-9a-f]{64}', digest):
            raise ValueError(f'No verified SHA256 for {name}')
        lines.append(f'{digest[7:]}  {name}\n')
    return ''.join(lines)


def updated_notes(repo, tag, assets, previous, built, commit, prerelease):
    generated = release_notes(repo, tag, assets, prerelease=prerelease)
    # Keep hand-written notes. Refresh only the generated download sections.
    body = previous.strip().replace('\r\n', '\n') or generated
    header = '#### Versioned manuals in Markdown'
    standard_intro = (rf'\A### Annotation Reviewer {re.escape(tag)} (?:pre-)?release\n\n'
                      r'(?:Download the archive for your platform\. )?Use \*\*SHA256SUMS\.txt\*\* to verify the downloads\.\n'
                      r'(?:For a split archive, download every part and see \*\*REASSEMBLE_SPLIT_ARCHIVES\.txt\*\*\.\n)?\n')
    body = re.sub(standard_intro, generated.split(header)[0], body)
    # A manual-only refresh can come from a newer commit than the existing release tag.
    if any(MANUAL_PDF.fullmatch(name) for name in built):
        manual_link = rf'(?m)^(- \[(?:English|Chinese) manual\]\(https://github.com/{re.escape(repo)}/blob/)[^/]+/docs/'
        body = re.sub(manual_link, lambda m: m[1] + commit + '/docs/', body)
    start, end = '<!-- ar:builds -->', '<!-- /ar:builds -->'
    provenance = {}
    if start in body and end in body:
        before, block = body.split(start, 1)
        block, after = block.split(end, 1)
        provenance.update(re.findall(r'^- (.+?): `([0-9a-f]{40})`$', block, re.M))
        body = (before + after).strip()
    # Keep video links added to Tutorials when updating just one component.
    videos = ''
    tutorials = re.search(r'(?m)^#### Tutorials\n\n((?:- .+\n?)+)\n?', body)
    if tutorials and '#### Tutorials' in generated:
        videos = ''.join(line for line in tutorials[1].splitlines(keepends=True)
                         if not line.startswith('- [Chapter 9 tutorial files') and line.strip() not in TUTORIAL_VIDEOS)
        body = body[:tutorials.start()] + body[tutorials.end():]
    sections = (r'(?m)^#### (?:Offline PDFs|Tutorials|Analysis and statistics example)\n\n'
                r'(?:- \[(?:(?:Chinese|English) user manual \(PDF|(?:English|Chinese) video tutorial on YouTube|'
                r'Chapter 9 tutorial files|Example project and backend source|'
                r'Installable backend \(wheel\))[^\n]*\n?)+\n?')
    body = re.sub(sections, '', body)
    links = ''.join(m[0] for m in re.finditer(sections, generated))
    if videos:
        links = re.sub(r'(?m)^#### Tutorials\n\n(?:- .+\n)+', lambda m: m[0] + videos.rstrip() + '\n', links)
    if 'Original software ' in body:
        body = body.replace('Original software ', links + 'Original software ', 1)
    else:
        body += '\n\n' + links
    if '#### Choose a build' in generated and '#### Choose a build' not in body:
        body += '\n\n#### Choose a build' + generated.split('#### Choose a build', 1)[1]
    provenance.update((component(name), commit) for name in built)
    tracked = {'analysis example', 'wheel'} & {component(name) for name in assets}
    lines = [f'- {key}: `{provenance[key]}`' for key in sorted(tracked) if key in provenance]
    if not lines:
        return body.rstrip() + '\n'
    return '\n'.join([body.rstrip(), '', start, '#### Component source commits', '', *lines, end, ''])


def split_archives(paths):
    for path in paths:
        if path.stat().st_size < 2**31:
            yield path
            continue
        if not platform_archive(path.name):
            raise ValueError(f'Unexpected oversized file: {path}')
        with path.open('rb') as src:
            part = 0
            while src.tell() < path.stat().st_size:
                dst = path.with_name(f'{path.name}.part-{part:02d}')
                with dst.open('wb') as out:
                    while out.tell() < 1900 * 2**20 and (chunk := src.read(4 * 2**20)):
                        out.write(chunk)
                yield dst
                part += 1


def publish():
    repo = os.environ['GH_REPO']
    tag = os.environ['AR_RELEASE_TAG']
    release_suite_name('release', tag)
    commit = os.environ['GITHUB_SHA']
    prerelease = os.environ['PUBLISH_MODE'] == 'prerelease'
    title = os.environ.get('INPUT_TITLE') or f'Annotation Reviewer v{tag.removeprefix("v")}'
    inputs = sorted(Path('release-assets').iterdir())
    if not inputs or not all(p.is_file() and p.stat().st_size and checked_asset(p.name) for p in inputs):
        raise ValueError('Empty or unexpected release component')
    paths = list(split_archives(inputs))
    endpoint = 'releases/tags/' + quote(tag, safe='')
    try:
        release = api(endpoint)
    except subprocess.CalledProcessError as e:
        if 'HTTP 404' not in (e.output or '') and '"status":"404"' not in (e.output or '').replace(' ', ''):
            raise
        # Leave existing Git tags untouched. GitHub creates a missing tag at this exact ref.
        gh('release', 'create', tag, '--target', commit, '--title', title,
           '--notes', release_notes(repo, tag, [], prerelease=prerelease),
           *(['--prerelease', '--latest=false'] if prerelease else ['--latest']))
        release = api(endpoint)
    if release.get('immutable') or (prerelease and not release['prerelease']):
        raise ValueError('Cannot modify an immutable release or downgrade a final release')
    rid = release['id']

    def current():
        return {a['name']: a for a in api(f'releases/{rid}/assets?per_page=100')}

    def remove(asset):
        api(f'releases/assets/{asset["id"]}', '--method', 'DELETE')

    def upload(path):
        expected = built.get(path.name) or sha(path)
        old = current().get(path.name)
        if old and old.get('digest') == expected:
            return
        # Stage same-name replacements so a failed upload cannot erase a working download.
        if old:
            staged = path.with_name(f'pending-{os.environ["GITHUB_RUN_ID"]}-{path.name}')
            path.rename(staged)
        else:
            staged = path
        gh('release', 'upload', tag, str(staged), '--clobber')
        new = current()[staged.name]
        if new.get('digest') != expected:
            raise ValueError(f'Upload digest mismatch: {path.name}')
        if old:
            remove(old)
            api(f'releases/assets/{new["id"]}', '-X', 'PATCH', '-f', 'name=' + path.name)

    built = {p.name: sha(p) for p in paths}
    for path in paths:
        upload(path)
    families = set(map(component, built))
    for name, asset in current().items():
        if checked_asset(name) and name not in built and component(name) in families:
            remove(asset)
    assets = current()
    with tempfile.TemporaryDirectory() as temp:
        helpfile = Path(temp) / 'REASSEMBLE_SPLIT_ARCHIVES.txt'
        if any('.part-' in name and platform_archive(name) for name in assets):
            helpfile.write_text('Download every part. Replace NAME.7z with the archive name.\n'
                                'Linux/macOS: cat NAME.7z.part-* > NAME.7z\n'
                                'Windows cmd: copy /b NAME.7z.part-* NAME.7z\n', encoding='utf8')
            upload(helpfile)
        elif helpfile.name in assets:
            remove(assets[helpfile.name])
        sums = Path(temp) / 'SHA256SUMS.txt'
        sums.write_text(checksums(assets), encoding='utf8')
        built[sums.name] = sha(sums)
        upload(sums)
        final = current()
        if not all(final[n]['digest'] == digest for n, digest in built.items()):
            raise ValueError('Release verification failed; keeping the Actions artifacts')
        notes = Path(temp) / 'notes.md'
        body = updated_notes(repo, tag, final, release.get('body') or '', built.keys() - {sums.name},
                             commit, prerelease)
        notes.write_text(body, encoding='utf8')
        gh('release', 'edit', tag, '--notes-file', str(notes),
           *(['--title', title] if os.environ.get('INPUT_TITLE') else []),
           *(['--prerelease=false'] if not prerelease and release['prerelease'] else []))
    print(f'Published {", ".join(built)} to {repo} {tag}')


if __name__ == '__main__':
    publish()
