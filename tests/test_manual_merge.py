import importlib.util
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
            import re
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
            self.assertEqual(count,16)
            text=output.read_text(encoding='utf-8')
            self.assertIn('# 0 Introduction',text)
            self.assertNotIn('](01_Basic_Operations.md',text)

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
