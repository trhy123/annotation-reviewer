"""Small command entry for single/batch inference through the existing Worker."""
import argparse
from collections import deque
import json
import os
from pathlib import Path
import subprocess
import sys
from PySide6.QtCore import QSettings
from app.paths import INFERENCE_WORKER_NAME, WORKER_NAMES, application_data_root, bundled_binary_root, bundled_candidate, is_packaged
from app.constants import PERFORMANCE_DEFAULTS
from app.config import SETTINGS_INI_PATH, DEFAULT_MODEL_PATH, DEFAULT_INFERENCE_OUTPUT_CONFIG, INFERENCE_RESULTS_DIR, resolve_config_path
from core.class_catalog import load_class_catalog
from inference.inference_config import default_preset, load_config
from inference.inference_artifacts import create_run_directory


def worker_command(settings, project=None, *, packaged=None):
    project=Path(project or application_data_root())
    packaged=is_packaged() if packaged is None else packaged
    configured=str(settings.value('inference/worker_path','') or '').strip()
    candidates=[]
    if configured:candidates.append(resolve_config_path(configured,project/INFERENCE_WORKER_NAME))
    if not packaged:candidates.append(project/'inference/inference_worker.py')
    suffix = '.exe' if sys.platform == 'win32' else ''
    for name in WORKER_NAMES:
        executable = name + suffix
        candidates.extend((bundled_candidate(Path(name)/executable),
                           bundled_binary_root()/name/executable, project/name/executable, project/executable))
    for path in candidates:
        if path.is_file():
            if path.suffix.lower()=='.py':
                python=str(settings.value('inference/python_executable','') or '').strip() or sys.executable
                return python,[str(path)]
            return str(path),[]
    raise ValueError('InferenceWorker was not found. Set inference/worker_path in settings.ini.')


def parser():
    result=argparse.ArgumentParser(prog='Reviewer inference',description='Run InferenceWorker for one or more videos.')
    result.add_argument('--video',type=Path,action='append',default=[],help='Repeat for multiple videos.')
    result.add_argument('--input-list',type=Path,help='UTF-8 text file: one video path per line, relative to the list.')
    result.add_argument('--model',type=Path)
    result.add_argument('--output-dir',type=Path)
    result.add_argument('--preset')
    result.add_argument('--device')
    result.add_argument('--mode',choices=['raw-only','raw-postprocess'],default='raw-postprocess')
    result.add_argument('--preview-end',type=int,default=0,help='Last frame to process; 0 processes all.')
    result.add_argument('--report',type=Path,help='Write the final batch summary as JSON, also on validation errors.')
    return result


def prepare(args,settings):
    base=Path(os.environ.get('ANNOTATION_REVIEWER_LAUNCH_CWD') or Path.cwd())
    def absolute(path,root=base):
        path=Path(path).expanduser()
        return (path if path.is_absolute() else root/path).resolve()
    videos=[absolute(path) for path in args.video]
    if args.input_list:
        source=absolute(args.input_list)
        videos.extend(absolute(line.strip(),source.parent) for line in source.read_text(encoding='utf-8-sig').splitlines() if line.strip())
    videos=list(dict.fromkeys(videos))
    if not videos:raise ValueError('Specify --video or --input-list.')
    for path in videos:
        if not path.is_file():raise ValueError(f'Video not found: {path}')
    model=absolute(args.model) if args.model else resolve_config_path(settings.value('inference/model_path',str(DEFAULT_MODEL_PATH)),DEFAULT_MODEL_PATH)
    if not model.is_file():raise ValueError(f'Model not found: {model}. Specify --model or configure inference/model_path.')
    output=absolute(args.output_dir) if args.output_dir else resolve_config_path(settings.value('inference/output_dir',DEFAULT_INFERENCE_OUTPUT_CONFIG),INFERENCE_RESULTS_DIR)
    if args.preview_end<0:raise ValueError('--preview-end must be nonnegative.')
    from app.settings import read_postprocess_settings
    stored=read_postprocess_settings(settings) if not args.preset else None
    preset=args.preset or (stored or {}).get('preset') or str(settings.value('inference/preset',default_preset()))
    config=load_config(preset,overrides=stored)
    program,prefix=worker_command(settings)
    names=load_class_catalog(settings.fileName())[0]
    from media.decoding import resolve_ffmpeg_executable,resolve_ffprobe_executable
    ffmpeg=resolve_ffmpeg_executable(str(settings.value('decoder/ffmpeg_path','ffmpeg')))
    ffprobe=resolve_ffprobe_executable(str(settings.value('decoder/ffprobe_path','ffprobe')),ffmpeg or 'ffmpeg')
    if str(settings.value('inference/decode_backend','ffmpeg')).lower()=='ffmpeg' and (not ffmpeg or not ffprobe):
        raise ValueError('FFmpeg and FFprobe are required for the FFmpeg backend. Configure decoder/ffmpeg_path and decoder/ffprobe_path.')
    return videos,model,output,config,(program,prefix),names,dict(ffmpeg=ffmpeg,ffprobe=ffprobe)


def main(argv=None):
    args=parser().parse_args(argv)
    report=dict(ok=False,jobs=[])
    try:
        from app.settings import migrate_inference_settings
        settings=QSettings(str(SETTINGS_INI_PATH),QSettings.Format.IniFormat)
        migrate_inference_settings(settings)
        videos,model,output,config,(program,prefix),names,media_tools=prepare(args,settings)
        for video in videos:
            run=create_run_directory(output,video)
            config_path=run/'postprocess_cli.json'
            config_path.write_text(json.dumps(config,ensure_ascii=False,indent=2),encoding='utf-8')
            command=[program,*prefix,'--video',str(video),'--model',str(model),'--output-dir',str(run),
                '--run-name',run.name,'--mode',args.mode,'--preset',config['preset'],'--postprocess-config',str(config_path),
                '--class-names',json.dumps(names),'--device',args.device or str(settings.value('inference/device','auto')),
                '--preview-end',str(args.preview_end)]
            options={'decode-backend':('inference/decode_backend','ffmpeg'),
                'ffmpeg-hwaccel':('inference/ffmpeg_hwaccel','none'),'ffmpeg-video-codec':('inference/ffmpeg_video_codec','auto'),
                'ffmpeg-threads':('inference/ffmpeg_threads',PERFORMANCE_DEFAULTS['inference/ffmpeg_threads']),
                'yolo-batch-size':('inference/yolo_batch_size',PERFORMANCE_DEFAULTS['inference/yolo_batch_size']),
                'predict-workers':('inference/predict_workers',PERFORMANCE_DEFAULTS['inference/predict_workers']),
                'pipeline':('inference/pipeline','track_batch'),'yolo-iou':('inference/yolo_iou',.45),
                'yolo-conf':('inference/yolo_conf',.10),'yolo-imgsz':('inference/yolo_imgsz',640),'yolo-max-det':('inference/yolo_max_det',300)}
            for option,(key,default) in options.items():command.extend(['--'+option,str(settings.value(key,default))])
            for name,value in media_tools.items():
                if value:command.extend(['--'+name+'-path',value])
            if str(settings.value('inference/half','0')).lower() in ('1','true','yes'):command.append('--half')
            tail=deque(maxlen=8)
            with subprocess.Popen(command,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                    text=True,encoding='utf-8',errors='replace') as worker:
                for line in worker.stdout:
                    tail.append(line.strip())
                    if sys.stdout is not None:print(line,end='',flush=True)
                code=worker.wait()
            report['jobs'].append(dict(video=str(video),output=str(run),exit_code=code,
                                       **({'error':'\n'.join(tail)} if code else {})))
        report['ok']=all(job['exit_code']==0 for job in report['jobs'])
    except (OSError,ValueError,RuntimeError) as exc:
        report['error']=str(exc)
        if sys.stderr is not None:print('Inference command failed: '+str(exc),file=sys.stderr)
    if args.report:
        path=Path(args.report).expanduser()
        if not path.is_absolute():path=Path(os.environ.get('ANNOTATION_REVIEWER_LAUNCH_CWD') or Path.cwd())/path
        try:
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
        except OSError as exc:
            if sys.stderr is not None:print('Cannot write inference report: '+str(exc),file=sys.stderr)
            return 1
    elif not report['ok'] and sys.stderr is None:
        from app.launch import write_startup_error_log
        write_startup_error_log(RuntimeError(report.get('error') or 'Inference failed. Run with --report for details.'))
    return 0 if report['ok'] else 1
