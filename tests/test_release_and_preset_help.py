import importlib.util
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from inference.inference_config import preset_tip

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('release_builder', ROOT/'packaging/build_release.py')
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


class PresetHelpTests(unittest.TestCase):
    def test_file_edits_and_invalid_values_have_no_builtin_fallback(self):
        with tempfile.TemporaryDirectory() as folder, patch('inference.inference_config.presets_directory', return_value=Path(folder)):
            path = Path(folder)/'custom.json'
            for value, expected in [(' Custom help ', 'Custom help'), ('', '--'), ('  ', '--'), (None, '--'), (42, '--')]:
                path.write_text(json.dumps({'preset':'General', 'aliases':['Default'], 'tips':{'dual_confidence':value}}), encoding='utf-8')
                self.assertEqual(preset_tip('General', 'dual_confidence'), expected)
                self.assertEqual(preset_tip('Default', 'dual_confidence'), expected)
                self.assertEqual(preset_tip('General', 'absent'), '--')
            for content in ('{broken', '[]', '{"preset":"General","tips":[]}', '{"preset":"General"}'):
                path.write_text(content, encoding='utf-8')
                self.assertEqual(preset_tip('General', 'dual_confidence'), '--')
            path.write_bytes(b'\xff\xfe\x80')
            self.assertEqual(preset_tip('General', 'dual_confidence'), '--')
            path.unlink()
            self.assertEqual(preset_tip('General', 'dual_confidence'), '--')

    def test_unreadable_file_returns_placeholder(self):
        with patch.object(Path, 'read_text', side_effect=PermissionError('denied')):
            self.assertEqual(preset_tip('General', 'dual_confidence'), '--')


class ReleaseTests(unittest.TestCase):
    def test_portable_readmes_link_to_downloads_and_bundled_documents(self):
        with tempfile.TemporaryDirectory() as folder:
            suite = Path(folder)
            builder.copy_suite_documents(suite)
            for name in ('README.md', 'README_zh.md'):
                text = (suite/name).read_text(encoding='utf-8')
                self.assertNotIn('github', text.lower())
                self.assertIn('https://annotation-reviewer.sourceforge.io/latest/', text)
                self.assertIn('youtube.com/playlist?list=PLC6HEy3K8YdA', text)
                self.assertIn('youtube.com/playlist?list=PLF9Sxh-xSPu4', text)
                for link in re.findall(r'\]\(([^)]+)\)', text):
                    if not link.startswith('https://'):
                        self.assertTrue((suite/link).is_file(), link)

    def test_gui_bundles_its_platform_settings_template(self):
        with tempfile.TemporaryDirectory() as folder:
            for target in ('windows','linux','macos'):
                build=Path(folder)/target
                def create_bundle(args,**kwargs):
                    dist=Path(args[args.index('--distpath')+1])
                    (dist/(builder.APP_NAME+('.app' if target=='macos' else ''))).mkdir()
                with self.subTest(target=target),patch.object(builder,'host_os',return_value=target), \
                        patch.dict(os.environ, {'SystemRoot': str(Path(folder)/'Windows')}), \
                        patch.object(builder,'run',side_effect=create_bundle) as run:
                    builder.pyinstaller_gui(Path(sys.executable),build)
                    command=run.call_args.args[0]
                    if target == 'windows':
                        self.assertEqual(run.call_args.kwargs['env']['PATH'].split(os.pathsep)[0],
                                         str(Path(folder)/'Windows'/'System32'))
                    self.assertIn(f'{ROOT / ("settings."+target+".ini")}{os.pathsep}.',command)
                    self.assertFalse(any('translations' in str(command[i+1]) for i, arg in enumerate(command) if arg == '--add-data'))
                    self.assertTrue((ROOT/f'settings.{target}.ini').is_file())

    def test_default_bundles_exclude_tensorrt_but_worker_keeps_onnx(self):
        with tempfile.TemporaryDirectory() as folder:
            for build in (builder.pyinstaller_gui, builder.pyinstaller_worker):
                def create_bundle(args, **kwargs):
                    dist = Path(args[args.index('--distpath') + 1])
                    (dist / args[args.index('--name') + 1]).mkdir()
                with self.subTest(build=build.__name__), patch.object(builder, 'host_os', return_value='linux'), \
                        patch.object(builder, 'run', side_effect=create_bundle) as run:
                    build(Path(sys.executable), Path(folder))
                    args = run.call_args.args[0]
                    excluded = {args[i+1] for i, arg in enumerate(args) if arg == '--exclude-module'}
                    self.assertLessEqual({'tensorrt', 'tensorrt_bindings', 'tensorrt_libs'}, excluded)
                    if build is builder.pyinstaller_worker:
                        self.assertFalse({'torch', 'onnx', 'onnxruntime'} & excluded)
        requirements = (ROOT/'packaging/requirements-worker.txt').read_text(encoding='utf-8')
        self.assertNotRegex(requirements, r'(?im)^\s*tensorrt')
        self.assertRegex(requirements, r'(?m)^onnxruntime\b')

    def test_suite_validation_checks_real_imports_worker_json_and_clean_linux_env(self):
        with tempfile.TemporaryDirectory() as folder:
            suite = Path(folder).resolve()
            for target in ('windows', 'linux', 'macos'):
                result = subprocess.CompletedProcess([], 0, '{"event":"device_probe","ok":true}\n', '')
                with self.subTest(target=target), patch.object(builder, 'run') as run, \
                     patch.object(builder.subprocess, 'run', return_value=result) as probe, \
                     patch.dict(os.environ, {'LD_LIBRARY_PATH':'host-only', 'LD_PRELOAD':'host-only'}):
                    builder.validate_suite(suite, target)
                    calls = [call for call in run.call_args_list if '--verify-gui-imports' in call.args[0]]
                    self.assertEqual(len(calls), 1)
                    self.assertNotEqual(calls[0].kwargs['cwd'], suite)
                    self.assertFalse(calls[0].kwargs['cwd'].is_relative_to(suite))
                    if target == 'linux':
                        self.assertNotIn('LD_LIBRARY_PATH', probe.call_args.kwargs['env'])
                        self.assertNotIn('LD_PRELOAD', probe.call_args.kwargs['env'])
                    self.assertTrue(any('--diagnose' in call.args[0] for call in run.call_args_list))
                for stdout, code in (('', 0), ('{"event":"device_probe","ok":false}', 0),
                                     ('{"event":"device_probe","ok":true}', 1)):
                    with patch.object(builder, 'run'), patch.object(builder.subprocess, 'run',
                            return_value=subprocess.CompletedProcess([], code, stdout, 'probe failed')):
                        with self.assertRaisesRegex(RuntimeError, 'device_probe failed'):
                            builder.validate_suite(suite, target, media_runtime=False)

    def test_notarization_refuses_adhoc_and_keeps_inside_out_signing(self):
        with tempfile.TemporaryDirectory() as folder:
            app = Path(folder)/'Reviewer.app'
            (app/'Contents').mkdir(parents=True)
            (app/'Contents/Info.plist').write_text('stub')
            with patch.object(builder, 'run') as run, patch.object(builder.subprocess, 'run',
                    return_value=subprocess.CompletedProcess([], 0, '', 'Signature=adhoc')):
                with self.assertRaisesRegex(ValueError, 'Developer ID'):
                    builder.notarize_bundle(app, app.parent/'output.zip', 'profile')
                self.assertEqual(run.call_count, 1)
            worker = app/'Contents/Helpers/Worker.app'
            (worker/'Contents').mkdir(parents=True)
            (worker/'Contents/Info.plist').write_text('stub')
            with patch.object(builder, 'sign') as sign:
                builder.sign_bundle(app, '-')
                self.assertEqual(sign.call_args_list[-2].args, (worker, '-'))
                self.assertEqual(sign.call_args_list[-1].args, (app, '-'))
                self.assertEqual(sign.call_args_list[-1].kwargs, {'outer':True})

    def test_source_checks_share_the_manual_build_workflow(self):
        import yaml
        workflows = ROOT/'.github/workflows'
        config = yaml.load((workflows/'build.yml').read_text(encoding='utf-8'), Loader=yaml.BaseLoader)
        self.assertEqual(set(config['on']), {'workflow_dispatch'})
        self.assertIn('ubuntu-22.04', config['jobs']['source-checks']['strategy']['matrix']['os'])
        self.assertIn('ubuntu-24.04', config['jobs']['source-checks']['strategy']['matrix']['os'])

    def test_portable_versioned_names(self):
        for key in ('windows-amd64-cpu', 'windows-amd64-cuda', 'macos-arm64-native', 'linux-amd64-cpu'):
            self.assertEqual(builder.release_suite_name(key, '0.55'), f'AnnotationReviewer-{key}-0.55')
            self.assertEqual(builder.release_suite_name(key, 'build-123'), f'AnnotationReviewer-{key}-build-123')
        self.assertEqual(builder.release_suite_name('macos-amd64-native', '0.55'),
                         'AnnotationReviewer-macos-Intel-native-0.55')
        self.assertEqual(builder.release_suite_name('linux-amd64-cpu', ''), 'AnnotationReviewer-linux-amd64-cpu')
        for tag in ('../escape', 'v1/2', '0.55 ', 'v1:', '.hidden', 'v1.'):
            with self.assertRaises(ValueError):
                builder.release_suite_name('windows-amd64-cpu', tag)

    def test_cli_plan_uses_environment_version(self):
        env = dict(os.environ, AR_RELEASE_TAG='0.55')
        result = subprocess.run([sys.executable, '-B', str(ROOT/'packaging/build_release.py'), '--plan'], env=env,
                                capture_output=True, text=True, encoding='utf-8', timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        plan = json.loads(result.stdout)
        self.assertTrue(plan['suite'].endswith('-0.55'))
        self.assertEqual(plan['release_tag'], '0.55')

    def test_workflow_archive_and_upload_use_same_version(self):
        import yaml
        workflow = yaml.safe_load((ROOT/'.github/workflows/build.yml').read_text(encoding='utf-8'))
        self.assertIn("format('build-{0}', github.run_number)", workflow['env']['AR_RELEASE_TAG'])
        uploads = {job: [step['with'] for step in data['steps']
                         if str(step.get('uses', '')).startswith('actions/upload-artifact@')]
                   for job, data in workflow['jobs'].items()}
        archives = [upload for job, items in uploads.items()
                    if job != 'manual-pdfs' and not job.startswith('analysis-') for upload in items]
        sources = {job for job, items in uploads.items() if items}
        self.assertEqual(len(sources), 8)
        self.assertTrue({'analysis-wheel', 'analysis-example'} <= sources)
        publishers = [job for name, job in workflow['jobs'].items() if name.startswith('publish-')]
        self.assertCountEqual([job['needs'] for job in publishers], [[name] for name in sources])
        for job in publishers:
            self.assertEqual(job['concurrency']['queue'], 'max')
            self.assertIn('success()', job['if'])
            self.assertIn('actions/artifacts/$id', job['steps'][-1]['run'])
        self.assertEqual(len(archives), 5)
        intel = builder.release_suite_name('macos-amd64-native', 'build-123') + '.zip'
        self.assertEqual(uploads['macos-intel'][0]['name'].replace('${{ env.AR_RELEASE_TAG }}', 'build-123'), intel)
        for upload in archives:
            self.assertIn('-${{ env.AR_RELEASE_TAG }}.', upload['name'])
            self.assertEqual(upload['path'], 'release/'+upload['name'])
        manuals = {upload['name']: upload['path'] for upload in uploads['manual-pdfs']}
        names = ['${{ steps.manuals.outputs.' + language + ' }}' for language in ('en', 'zh', 'zh_cn')]
        self.assertEqual(manuals, {name: 'release/'+name for name in names})
        self.assertIn('manual-pdfs', workflow['jobs']['publish-release']['needs'])

    def test_relative_cache_follows_relocated_project_and_child_process(self):
        script = (ROOT/'start_annotation_reviewer.bat').read_text(encoding='utf-8')
        self.assertIn('cd /d "%~dp0"', script)
        match = re.search(r'set "PYTHONPYCACHEPREFIX=([^"\r\n]+)"', script)
        self.assertIsNotNone(match)
        prefix = match.group(1)
        self.assertFalse(Path(prefix).is_absolute())
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder)/'original'
            source.mkdir()
            (source/'cache_probe_module.py').write_text('value = 1\n', encoding='utf-8')
            moved = Path(folder)/'moved'
            source.rename(moved)
            moved = moved.resolve()
            env = dict(os.environ, PYTHONPYCACHEPREFIX=prefix)
            env.pop('PYTHONDONTWRITEBYTECODE', None)
            child = 'import cache_probe_module; from pathlib import Path; print(Path(cache_probe_module.__cached__).resolve())'
            parent = 'import subprocess,sys; subprocess.run([sys.executable,"-c",'+repr(child)+'],check=True)'
            result = subprocess.run([sys.executable, '-X', 'pycache_prefix='+prefix, '-c', parent], cwd=moved,
                                    env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            cached = Path(result.stdout.strip())
            self.assertTrue(cached.is_relative_to((moved/prefix).resolve()))
            self.assertTrue(cached.is_file())
            self.assertFalse((moved/'__pycache__').exists())


if __name__ == '__main__':
    unittest.main()
