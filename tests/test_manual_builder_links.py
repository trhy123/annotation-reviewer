import importlib.util
from pathlib import Path
import tempfile
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('manual_builder', ROOT/'docs/build/build_manual.py')
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


class ManualBuilderLinkTests(unittest.TestCase):
    def test_cli_prompts_for_missing_inputs_and_missing_folder_writes_nothing(self):
        script=ROOT/'docs/build/build_manual.py'
        result=subprocess.run([sys.executable,str(script)],input='',capture_output=True,text=True)
        self.assertNotEqual(result.returncode,0)
        self.assertIn('Source document folder:',result.stdout)
        self.assertIn('Cancelled',result.stderr)
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);output=root/'manual.md'
            result=subprocess.run([sys.executable,str(script),'--docs',str(root/'missing'),'--output',str(output)],capture_output=True,text=True)
            self.assertEqual(result.returncode,1)
            self.assertIn('Document folder not found',result.stderr)
            self.assertNotIn('Traceback',result.stderr)
            self.assertFalse(output.exists())
            docs=root/'chapters';docs.mkdir()
            (docs/'00_Introduction.md').write_text('# 0 Introduction\n',encoding='utf-8')
            result=subprocess.run([sys.executable,str(script)],input=str(docs)+'\n'+str(output)+'\n',capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertIn('Output Markdown file',result.stdout)
            self.assertIn('# 0 Introduction',output.read_text(encoding='utf-8'))

    def test_merge_replaces_an_existing_file_and_preserves_it_if_locked(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            docs = root/'chapters'
            docs.mkdir()
            (docs/'00_Introduction.md').write_text('# 0 Introduction\n', encoding='utf-8')
            output = root/'manual.md'
            output.write_text('previous edition\n', encoding='utf-8')
            with patch.object(Path, 'replace', side_effect=PermissionError('locked')):
                with self.assertRaisesRegex(OSError, 'Cannot replace'):
                    builder.merge_manual(docs, output)
            self.assertEqual(output.read_text(encoding='utf-8'), 'previous edition\n')
            self.assertEqual(set(root.iterdir()), {docs, output})
            builder.merge_manual(docs, output)
            self.assertEqual(output.read_text(encoding='utf-8'), '# 0 Introduction\n')
            self.assertEqual(set(root.iterdir()), {docs, output})

    def test_shading_starts_on_the_first_data_row_after_pandoc_footer(self):
        shell = shutil.which('pwsh') or shutil.which('powershell')
        if not shell:
            self.skipTest('PowerShell required to format the TeX table.')
        for footer in (r'\bottomrule'+'\n', r'\bottomrule\noalign{}'+'\n'+r'\endlastfoot'+'\n'):
            with self.subTest(footer=footer), tempfile.TemporaryDirectory() as folder:
                work = Path(folder)
                script = work/'format-tables.ps1'
                shutil.copy2(ROOT/'docs/build/format-tables.ps1', script)
                path = work/'manual_content.tex'
                newer_pandoc = 'endlastfoot' in footer
                body = (
                    r'\begin{longtable}[]{@{}p{\real{0.5}}p{\real{0.5}}@{}}'+'\n'
                    r'\toprule\noalign{}'+'\n'
                    r'Header & Header \\'+'\n'
                    r'\midrule\noalign{}'+'\n'
                    r'\endhead'+'\n'
                    + (footer if newer_pandoc else '') +
                    r'First & row \\'+'\n'
                    r'Second & row \\'+'\n'
                    + ('' if newer_pandoc else footer) +
                    r'\end{longtable}'+'\n')
                path.write_text(body, encoding='utf-8')
                subprocess.run([shell, '-NoProfile', '-File', str(script), path.name, 'manual.tex'],
                               check=True, capture_output=True, text=True, cwd=work)
                formatted = path.read_text(encoding='utf-8')
                self.assertIn(r'\endfoot'+'\n'+r'\rowcolor{rowshade}'+'\n'+'First', formatted)
                self.assertIn(r'\rowcolor{white}'+'\n'+'Second', formatted)
                self.assertNotIn(r'\endlastfoot', formatted)

    def test_english_chapter_links_code_labels_and_literal_code(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            docs = root/'docs/en'
            docs.mkdir(parents=True)
            asset = root/'docs/shared/schema.json'
            asset.parent.mkdir()
            asset.write_text('{"version": 1}', encoding='utf-8')
            (docs/'00_User_Manual.md').write_text(
                '# 0 Introduction\n\n'
                '[Basic Operations](01_Basic_Operations.md#11-saving-annotations)\n\n'
                '[`schema.json`](../shared/schema.json)\n\n'
                '`[literal](missing.json)`\n', encoding='utf-8')
            (docs/'01_Basic_Operations.md').write_text(
                '# 1 Basic Operations\n\n## 1.1 Saving Annotations\n', encoding='utf-8')
            output = root/'output/manual.md'
            self.assertEqual(builder.merge_manual(docs, output), (2, 0))
            merged = output.read_text(encoding='utf-8')
            self.assertIn('[Basic Operations](#11-saving-annotations)', merged)
            self.assertIn('[`schema.json`](../docs/shared/schema.json)', merged)
            self.assertIn('`[literal](missing.json)`', merged)
            self.assertFalse((output.parent/'manual_assets').exists())
            self.assertEqual(asset.read_text(encoding='utf-8'),'{"version": 1}')


if __name__ == '__main__':
    unittest.main()
