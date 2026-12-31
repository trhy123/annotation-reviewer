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

    def test_mirror_only_touches_latest_version_and_redirect(self):
        uploads = []

        def run(cmd, check):
            if cmd[:3] == ['gh', 'release', 'download']:
                self.assertEqual(cmd[6:], ['--pattern', self.pdf])
                (Path(cmd[5]) / self.pdf).write_bytes(b'pdf')
            else:
                self.assertEqual(cmd[0], 'rsync')
                self.assertNotIn('--delete', cmd)
                uploads.append((cmd[-1], {p.name: p.read_text(encoding='utf-8')
                                           for p in Path(cmd[-2]).iterdir()}))

        with patch.dict('os.environ', SF_USER='test'), \
                patch.object(mirror, 'api', return_value=self.release) as api, \
                patch.object(mirror.subprocess, 'run', run), \
                patch.object(mirror, 'sftp', return_value={self.pdf, 'README.md'}) as sftp:
            mirror.mirror()
        self.assertEqual([c.args for c in api.call_args_list], [('/latest',), ('/latest',)])
        sftp.assert_called_once_with('cd 0.84', 'ls -1')
        (folder, files), (web, page) = uploads
        self.assertTrue(folder.endswith(':/home/frs/project/annotation-reviewer/0.84/'))
        self.assertEqual(set(files), {self.pdf, 'README.md'})
        self.assertNotIn('SHA256SUMS', files['README.md'])
        self.assertIn('/files/0.84/' + self.pdf + '/download', files['README.md'])
        self.assertTrue(web.endswith(':/home/project-web/annotation-reviewer/htdocs/latest/'))
        self.assertEqual(set(page), {'index.html'})
        self.assertIn('content="0; url=https://sourceforge.net/projects/annotation-reviewer/files/0.84/"',
                      page['index.html'])
        self.assertNotIn('/download', page['index.html'])

    def test_incomplete_upload_or_changed_version_keeps_previous_redirect(self):
        for listing, last in [({self.pdf}, self.release),
                              ({self.pdf, 'README.md'}, dict(self.release, id=2))]:
            with patch.object(mirror, 'api', side_effect=[self.release, last]), \
                    patch.object(mirror, 'upload_release'), \
                    patch.object(mirror, 'sftp', return_value=listing), \
                    patch.object(mirror, 'publish_redirect') as redirect:
                with self.assertRaisesRegex(RuntimeError, 'Incomplete upload'):
                    mirror.mirror()
                redirect.assert_not_called()
