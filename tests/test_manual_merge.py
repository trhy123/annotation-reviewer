import importlib.util
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('manual_builder',ROOT/'docs/build/build_manual.py')
builder=importlib.util.module_from_spec(spec);spec.loader.exec_module(builder)


class ManualMergeTests(unittest.TestCase):
    def test_real_manual_merges_in_order_with_unique_anchors(self):
        with tempfile.TemporaryDirectory() as folder:
            output=Path(folder)/'manual.md'
            count,_=builder.merge_manual(ROOT/'docs/zh',output)
            text=output.read_text(encoding='utf-8')
            files=sorted(path for path in (ROOT/'docs/zh').iterdir() if builder.CHAPTER.match(path.name))
            self.assertEqual(count,len(files))
            anchors=[]
            for line,prose in builder.prose_lines(text):
                if prose and builder.HEADING.match(line.rstrip()):
                    heading=re.sub(r'^#{1,6}\s+', '',line).strip().rstrip('#').rstrip()
                    anchors.append(builder.github_slug(heading))
            self.assertNotIn('<a id=',text)
            self.assertEqual(len(anchors),len(set(anchors)))
            for target in re.findall(r'\]\(#([^)]*)\)',text):self.assertIn(target,anchors)
            for source in files:
                heading=source.read_text(encoding='utf-8-sig').splitlines()[0]
                self.assertIn(heading,text)

    def test_english_manual_merges_with_translated_names_and_anchors(self):
        with tempfile.TemporaryDirectory() as folder:
            output=Path(folder)/'manual.md'
            count,_=builder.merge_manual(ROOT/'docs/en',output)
            chinese_chapters = [path for path in (ROOT/'docs/zh').iterdir() if builder.CHAPTER.match(path.name)]
            self.assertEqual(count, len(chinese_chapters))
            text=output.read_text(encoding='utf-8')
            self.assertIn('# 0 Introduction',text)
            self.assertNotIn('](01_Basic_Operations.md',text)

    def test_bilingual_parts_chapters_and_figures(self):
        outlines = []
        with tempfile.TemporaryDirectory() as folder:
            for language in ('zh', 'en'):
                output = Path(folder) / f'{language}.md'
                _, assets = builder.merge_manual(ROOT/'docs'/language, output)
                text = output.read_text(encoding='utf-8')
                headings = [(len(m[1]), m[2]) for line, prose in builder.prose_lines(text)
                            if prose and (m := builder.HEADING.match(line.rstrip()))]
                self.assertEqual([n for depth, n in headings if depth == 2],
                                 [str(i) for i in range(23)] + ['A', 'B'])
                self.assertTrue(all(depth == n.count('.') + 2 for depth, n in headings))
                parts = re.findall(r'^# (.+)\n\n## (\d+|[AB]) ', text, re.M)
                self.assertEqual([n for _, n in parts if n != '0'],
                                 ['1', '3', '8', '12', '15', '17', '20', 'A'])
                self.assertGreater(assets, 0)
                outlines.append(headings)
        self.assertEqual(*outlines)

    def test_source_chapter_links_do_not_require_rename_fallback(self):
        for language, readme in [('en', 'README.md'), ('zh', 'README_zh.md')]:
            directory = ROOT/'docs'/language
            chapters = [p for p in directory.iterdir() if builder.CHAPTER.match(p.name)]
            anchors = {p: {builder.github_slug(line.strip().split(' ', 1)[1])
                           for line, prose in builder.prose_lines(p.read_text(encoding='utf-8'))
                           if prose and builder.HEADING.match(line.rstrip())} for p in chapters}
            for source in chapters + [directory/'Video_Index.md', directory.parent/('ARCHITECTURE_zh.md' if language == 'zh' else 'ARCHITECTURE.md'), ROOT/readme]:
                for line, prose in builder.prose_lines(source.read_text(encoding='utf-8')):
                    if not prose:
                        continue
                    for link in builder.LINK.finditer(line):
                        name, _, slug = link[2].partition('#')
                        target = source.parent / name
                        if target.parent == directory and builder.CHAPTER.match(target.name):
                            self.assertIn(target, anchors, source.name)
                            if slug:
                                self.assertIn(slug, anchors[target], source.name)

    def test_manual_video_links_match_indexed_steps(self):
        link = re.compile(r'\[[^\]\n]*?(\d+:\d\d(?::\d\d)?)\]\(https://www.youtube.com/watch\?v=([\w-]+)&t=(\d+)s\)')

        def timestamps(text):
            for stamp, video, seconds in link.findall(text):
                total = 0
                for part in stamp.split(':'):
                    total = total * 60 + int(part)
                self.assertEqual(total, int(seconds), stamp)
                yield video, total

        for language in ('zh', 'en'):
            directory = ROOT/'docs'/language
            rows = (directory/'Video_Index.md').read_text(encoding='utf-8').splitlines()
            steps = set()
            for row in rows:
                if not row.startswith('| ['):
                    continue
                (video, start), (target, step) = timestamps(row)
                self.assertEqual(video, target)
                self.assertLess(start, step)
                steps.add((video, step))
            self.assertEqual(len(steps), 183)
            for path in directory.glob('[0-9][0-9]_*.md'):
                targets = set(timestamps(path.read_text(encoding='utf-8')))
                if not path.name.startswith('00_'):
                    self.assertTrue(targets, path.name)
                self.assertLessEqual(targets, steps, path.name)

    def test_duplicate_chapter_number_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in ('00_one.md', '00_two.md'):
                (root/name).write_text('# 0 Introduction\n', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'unique'):
                builder.merge_manual(root, root/'manual.md')

    def test_geometry_walkthrough_uses_translated_controls(self):
        _, strings = json.loads((ROOT/'translations/zh_CN.json').read_text(encoding='utf-8'))
        chapter_controls = {
            '13': ('Add bar', 'Review Scale', 'Delete', 'Apply selection',
                   'Advanced', 'Grid coverage', 'Entire canvas'),
            '14': ('Enable', 'Review Camera', 'Fixed video', 'Fixed canvas'),
        }
        for number, controls in chapter_controls.items():
            chapter = next((ROOT/'docs/zh').glob(f'{number}_*.md'))
            text = chapter.read_text(encoding='utf-8')
            english_chapter = next((ROOT/'docs/en').glob(f'{number}_*.md'))
            english_text = english_chapter.read_text(encoding='utf-8')
            for english in controls:
                with self.subTest(chapter=chapter.name, control=english):
                    label = f'**{english}**'
                    self.assertIn(f'**{strings[english]}**', builder.localize_controls(text))
                    self.assertIn(label, text, f'Missing GUI label {label}')
                    self.assertRegex(english_text, rf'(?<!\w){re.escape(english)}(?!\w)')

    def test_chinese_control_labels_leave_code_unchanged(self):
        path = next((ROOT/'docs/zh').glob('07_*.md'))
        sample = path.read_text(encoding='utf-8')
        self.assertIn('<span title="姿态 CSV（frame0、框、关键点）">**Pose CSV (frame0, box, keypoints)**</span>', sample)
        result = builder.localize_controls(sample)
        self.assertIn('**姿态 CSV（frame0、框、关键点）**', result)
        self.assertIn('**姿态 NPZ 序列（000000.npz）**', result)
        self.assertNotIn('<span title=', result)
        code = '~~~html\n<span title="文件">**File**</span>\n~~~'
        self.assertEqual(builder.localize_controls(code), code)

    def test_python_api_chapter_examples_match_in_both_languages(self):
        examples = []
        for language in ('en', 'zh'):
            path = next((ROOT/'docs'/language).glob('21_*.md'))
            text = path.read_text(encoding='utf-8')
            blocks = re.findall(r'```python\n(.*?)```', text, re.S)
            self.assertTrue(blocks)
            for block in blocks:
                compile(block, str(path), 'exec')
            examples.append(blocks)
        self.assertEqual(*examples)

    def test_pixel_example_honors_explicit_exclusion_in_both_formats(self):
        chapters = [next((ROOT/'docs'/language).glob('22_*.md')) for language in ('en', 'zh')]
        for file in chapters:
            chapter = file.read_text(encoding='utf-8')
            section = chapter.split('### 22.2.2 ', 1)[1].split('### 22.2.3 ', 1)[0]
            code = section.split('```python\n', 1)[1].split('\nrows, metadata = read_annotations(', 1)[0]
            namespace = {}
            exec(compile(code, str(file), 'exec'), namespace)
            for with_keep in (False, True):
                with self.subTest(file=file.name, with_keep=with_keep), tempfile.TemporaryDirectory() as folder:
                    root = Path(folder)
                    columns = ['frame', 'track_id', 'x', 'y']
                    rows = [(frame, 1, frame * 10, 0) for frame in range(1, 4)]
                    if with_keep:
                        columns.append('analysis_keep')
                        rows = [(*row, int(row[0] != 2)) for row in rows]
                    csv_file = root/'track.csv'
                    csv_file.write_text('\n'.join(','.join(map(str, row)) for row in [columns, *rows]),
                                        encoding='utf-8')
                    sqlite = root/'track.sqlite'
                    with closing(sqlite3.connect(sqlite)) as db:
                        db.execute('PRAGMA application_id = 0x41524755')
                        db.execute('PRAGMA user_version = 1')
                        db.execute('CREATE TABLE metadata (key, value)')
                        db.execute('INSERT INTO metadata VALUES (?, ?)', ('columns', json.dumps(columns)))
                        db.execute(f'CREATE TABLE reviewed_detections (_row_order INTEGER PRIMARY KEY, {", ".join(columns)})')
                        db.executemany(f'INSERT INTO reviewed_detections ({", ".join(columns)}) '
                                       f'VALUES ({", ".join("?" for _ in columns)})', rows)
                        db.commit()
                    expected = ('1', 0., None, None) if with_keep else ('1', .2, 20., 100.)
                    for source in (csv_file, sqlite):
                        values, _ = namespace['read_annotations'](source)
                        result = list(namespace['summarize_motion'](values, 10., 1, 3))
                        self.assertEqual(result, [expected], source.name)

    def test_range_save_examples_describe_an_independent_file(self):
        for language, destination in (('en', 'a separate SQLite file'), ('zh', '独立 SQLite 文件')):
            chapter = next((ROOT/'docs'/language).glob('01_*.md'))
            text = chapter.read_text(encoding='utf-8')
            example_section = text.split('### 1.5.4', 1)[1].split('### 1.5.5', 1)[0]
            self.assertTrue(destination in example_section, f'Missing separate destination in {chapter.name}')

    def test_fragments_unicode_assets_and_code_fences(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);docs=root/'docs';docs.mkdir()
            (docs/'00_目录.md').write_text('# 0 目录\n[go](01_章节.md#11-测试)\n```md\n[code](missing.md)\n```\n',encoding='utf-8')
            (docs/'01_章节.md').write_text('# 1 章节\n## 1.1 测试\n[back](00_目录.md)\n![图](<image one.png>)\n`[literal](missing.md)`\n',encoding='utf-8')
            (docs/'image one.png').write_bytes(b'asset')
            output=root/'out/book.md';builder.merge_manual(docs,output)
            text=output.read_text(encoding='utf-8')
            self.assertIn('[go](#11-测试)',text)
            self.assertIn('[code](missing.md)',text)
            self.assertIn('`[literal](missing.md)`',text)
            self.assertEqual((root/'out/book_assets/image one.png').read_bytes(),b'asset')

    def test_bad_link_does_not_overwrite_existing_output(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);docs=root/'docs';docs.mkdir()
            (docs/'00_目录.md').write_text('# 0 目录\n[bad](00_目录.md#missing)\n',encoding='utf-8')
            output=root/'out.md';output.write_text('keep')
            with self.assertRaises(ValueError):builder.merge_manual(docs,output)
            self.assertEqual(output.read_text(),'keep')

    def test_renamed_file_and_heading_follow_numbers_without_rewriting_source(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);docs=root/'docs';docs.mkdir()
            (docs/'00_目录.md').write_text('# 0 任意名称\n[chapter](01_旧名.md)\n[section](01_旧名.md#11-旧标题)\n',encoding='utf-8')
            source=docs/'01_新文件名.md'
            source.write_text('# 1 完全不同的名称\n## 1.1 新 Title 名称\n',encoding='utf-8')
            before=source.read_bytes();output=root/'out.md'
            builder.merge_manual(docs,output)
            text=output.read_text(encoding='utf-8')
            self.assertIn('[chapter](#1-完全不同的名称)',text)
            self.assertIn('[section](#11-新-title-名称)',text)
            self.assertEqual(source.read_bytes(),before)
