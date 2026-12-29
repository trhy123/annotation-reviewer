"""File opening and optional review navigation for source and packaged startup."""
from pathlib import Path
import argparse
import os
from app.paths import application_data_root


def open_documents(window, annotation=None, video=None, *, manual_track=None, raw_cache=None):
    """Open explicit source files normally, without requiring a Boutlist."""
    from ui.review_queue import open_documents as open_files
    return open_files(window,annotation,video,manual_track=manual_track,raw_cache=raw_cache)


def open_review_queue(window, path, index=0, boutlist=None):
    """Attach a CSV queue and navigate to a zero-based item; call on the GUI thread."""
    from ui.review_queue import open_review_queue as open_queue
    return open_queue(window, path, index, boutlist=boutlist)


def open_review_target(window, target, boutlist=None):
    """Open one target mapping (annotation_file, frames and IDs) on the GUI thread."""
    from core.review_queue import normalize_target
    from ui.review_queue import navigate_target
    return navigate_target(window, normalize_target(target, Path.cwd()), boutlist)


def queue_from_args(argv):
    parser=argparse.ArgumentParser(add_help=False)
    parser.add_argument('--review-queue',type=Path)
    parser.add_argument('--review-index',type=int,default=0)
    args,_=parser.parse_known_args(argv)
    default=application_data_root()/'review_queue.csv'
    return args.review_queue or (default if default.is_file() else None),args.review_index


def launch_args(argv):
    parser=argparse.ArgumentParser(add_help=False,exit_on_error=False)
    parser.add_argument('files',nargs='*',type=Path)
    parser.add_argument('--annotation',type=Path)
    parser.add_argument('--video',type=Path)
    parser.add_argument('--manual-track','--trk',dest='manual_track',type=Path)
    parser.add_argument('--raw-cache',type=Path)
    parser.add_argument('--review',action='store_true')
    parser.add_argument('--review-queue',type=Path)
    parser.add_argument('--review-index',type=int,default=0)
    parser.add_argument('--boutlist',type=Path)
    parser.add_argument('--start','--start-frame',dest='start',type=int)
    parser.add_argument('--end','--end-frame',dest='end',type=int)
    parser.add_argument('--ids')
    parser.add_argument('--replay', type=Path)
    parser.add_argument('--replay-step', type=int)
    parser.add_argument('--replay-play', action='store_true')
    args,_=parser.parse_known_intermixed_args(argv)
    from core.reviewer_core import IMAGE_EXTENSIONS, VIDEO_EXTENSIONS
    for path in args.files:
        kind='video' if path.suffix.lower() in VIDEO_EXTENSIONS | IMAGE_EXTENSIONS else 'manual_track' if path.suffix.lower()=='.trk' else 'annotation'
        if getattr(args,kind) is not None:raise ValueError(f'Specify only one {kind} file.')
        setattr(args,kind,path)
    targeted=args.review or any(value is not None for value in (args.start,args.end,args.ids))
    sources=('annotation','video','manual_track','raw_cache')
    if args.replay is not None:
        if targeted or args.review_queue or args.boutlist or args.review_index or any(getattr(args,n) for n in sources):
            raise ValueError('Use --replay separately from project or review options.')
        if args.replay_step is not None and args.replay_step < 0:
            raise ValueError('--replay-step must be non-negative.')
    elif args.replay_step is not None or args.replay_play:
        raise ValueError('Specify --replay for playback options.')
    if args.review_queue is not None and (targeted or any(getattr(args,name) is not None for name in sources)):
        raise ValueError('Use either --review-queue or individual files and target options.')
    if targeted and args.annotation is None:raise ValueError('Review navigation requires an annotation file.')
    args.review=targeted
    base=Path(os.environ.get('ANNOTATION_REVIEWER_LAUNCH_CWD') or Path.cwd())
    for name in (*sources,'review_queue','boutlist','replay'):
        path=getattr(args,name)
        if path is not None:
            path=path.expanduser()
            setattr(args,name,(path if path.is_absolute() else base/path).resolve())
    return args


def install(window, argv):
    try:
        args=launch_args(argv)
        if args.replay is not None:
            from ui.script_dialog import show_script_dialog
            dialog = show_script_dialog(window)
            dialog.tabs.setCurrentIndex(1)
            dialog.replay.path.setText(str(args.replay))
            dialog.replay.open_package(step=args.replay_step or 0, play=args.replay_play)
            return dialog
        if args.review:
            from core.review_queue import normalize_target
            from ui.review_queue import open_review_queue as attach
            target=normalize_target(dict(annotation_file=args.annotation,origin_video_file=args.video,
                manual_track_file=args.manual_track,raw_cache=args.raw_cache,
                start_frame=args.start,end_frame=args.end,target_ids=args.ids),Path.cwd())
            return attach(window,None,target=target,boutlist=args.boutlist)
        if args.boutlist is not None and any(getattr(args,name) is not None for name in ('annotation','video','manual_track','raw_cache')):
            raise ValueError('--boutlist is supported only with --review or --review-queue.')
        if any(getattr(args,name) is not None for name in ('annotation','video','manual_track','raw_cache')):
            return open_documents(window,args.annotation,args.video,manual_track=args.manual_track,raw_cache=args.raw_cache)
        path,index=queue_from_args(argv)
        if path is not None:
            if args.review_queue is not None:path=args.review_queue
            return open_review_queue(window,path,index,boutlist=args.boutlist)
        if args.boutlist is not None:
            raise ValueError('--boutlist is supported only with --review or --review-queue.')
    except (OSError, ValueError, RuntimeError, argparse.ArgumentError) as exc:
        from PySide6.QtWidgets import QMessageBox
        from app.i18n import tr
        QMessageBox.warning(window,tr('Cannot open startup files'),tr(str(exc)))
    return None
