import hashlib
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'packaging'))
try:
    import mirror_sourceforge as mirror
finally:
    sys.path.pop(0)


class SourceForgeMirrorTests(unittest.TestCase):
    def setUp(self):
        self.pdf = 'AnnotationReviewer_UserDocumentation_20261230_en.pdf'
        self.url = 'https://github.com/trhy123/annotation-reviewer/releases/download/0.84/' + self.pdf
        self.release = dict(
            id=1, tag_name='0.84', draft=False, prerelease=False, updated_at='today',
            body=f'Use **SHA256SUMS.txt** to verify the downloads.\n[Manual]({self.url})',
            assets=[dict(name=self.pdf, digest='sha256:' + hashlib.sha256(b'pdf').hexdigest(),
                         browser_download_url=self.url), dict(name='SHA256SUMS.txt'),
                    dict(name='Source code.zip'), dict(name='Source code.tar.gz')])

        self.uploads = []
        self.enterContext(patch.dict('os.environ', SF_USER='test'))

    def run_transfer(self, cmd, check):
        if cmd[:3] == ['gh', 'release', 'download']:
            self.assertEqual(cmd[6:], ['--pattern', self.pdf])
            (Path(cmd[5]) / self.pdf).write_bytes(b'pdf')
        else:
            self.assertEqual(cmd[0], 'rsync')
            self.assertNotIn('--delete', cmd)
            self.assertNotIn('--delay-updates', cmd)
            self.uploads.append((cmd[-1], {p.name: p.read_text(encoding='utf-8')
                                           for p in Path(cmd[-2]).iterdir()}))

    def read_back(self, cmd, cwd, text, input):
        destination, files = self.uploads[-1]
        host, folder = destination.split(':')
        doc = 'README.md' if host.endswith('@frs.sourceforge.net') else 'index.html'
        self.assertEqual(cmd, ['sftp', '-q', '-b', '-', host])
        self.assertEqual(input, f'cd {folder}\nls -1\nget {doc} received\n')
        (Path(cwd) / 'received').write_text(files[doc], encoding='utf-8')
        return '\n'.join(files)

    def test_mirror_only_touches_latest_version_and_redirect(self):
        with patch.object(mirror, 'api', return_value=self.release) as api, \
                patch.object(mirror.subprocess, 'run', self.run_transfer), \
                patch.object(mirror.subprocess, 'check_output', self.read_back):
            mirror.mirror()
        self.assertEqual([c.args for c in api.call_args_list], [('/latest',), ('/latest',)])
        (folder, files), (web, page) = self.uploads
        self.assertTrue(folder.endswith(':/home/frs/project/annotation-reviewer/0.84/'))
        self.assertEqual(set(files), {self.pdf, 'README.md'})
        self.assertNotIn('SHA256SUMS', files['README.md'])
        self.assertIn('/files/0.84/' + self.pdf + '/download', files['README.md'])
        self.assertTrue(web.endswith(':/home/project-web/annotation-reviewer/htdocs/latest/'))
        self.assertEqual(set(page), {'index.html'})
        self.assertIn('content="0; url=https://sourceforge.net/projects/annotation-reviewer/files/0.84/"',
                      page['index.html'])
        self.assertNotIn('/download', page['index.html'])

    def test_mirror_links_to_local_pdfs_and_the_english_playlist(self):
        home = 'https://github.com/trhy123/annotation-reviewer'
        self.release['body'] = (
            f'#### Versioned manuals in Markdown\n\n- [English manual]({home}/blob/main/docs/en/)\n\n'
            f'#### Offline PDFs\n\n- [English PDF]({self.url})\n\n'
            f'#### Tutorials\n\n- Tutorial files\n\nOriginal software [AGPL-3.0-only]({home}/blob/main/LICENSE).\n'
            f'<{home}>\n{home}/issues\n')
        assets = {self.pdf: self.release['assets'][0]}
        notes = mirror.mirror_notes(self.release, assets)
        self.assertNotIn('github.com', notes)
        self.assertNotIn('Versioned manuals', notes)
        self.assertIn('Original software AGPL-3.0-only.', notes)
        self.assertIn('/files/0.84/' + self.pdf + '/download', notes)
        self.assertEqual(notes.count(mirror.TUTORIAL_VIDEO), 1)
        self.release['body'] = notes
        self.assertEqual(mirror.mirror_notes(self.release, assets), notes)

    def test_discarded_readme_keeps_previous_redirect(self):
        def stale(cmd, cwd, text, input):
            (Path(cwd) / 'received').write_bytes(b'old')
            return self.pdf + '\nREADME.md\n'

        with patch.object(mirror, 'api', return_value=self.release), \
                patch.object(mirror.subprocess, 'run', self.run_transfer), \
                patch.object(mirror.subprocess, 'check_output', stale):
            with self.assertRaisesRegex(RuntimeError, 'Remote README.md differs'):
                mirror.mirror()
        self.assertEqual(len(self.uploads), 1)

    def test_changed_version_keeps_previous_redirect(self):
        with patch.object(mirror, 'api', side_effect=[self.release, dict(self.release, id=2)]), \
                patch.object(mirror, 'upload_release'), patch.object(mirror, 'publish_redirect') as redirect:
            with self.assertRaisesRegex(RuntimeError, 'Release changed'):
                mirror.mirror()
            redirect.assert_not_called()
