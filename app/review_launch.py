"""Optional review navigation, shared by source and packaged startup."""
from pathlib import Path
import argparse
from app.paths import application_data_root


def open_review_queue(window, path, index=0):
    """Attach a CSV queue and navigate to a zero-based item; call on the GUI thread."""
    from ui.review_queue import open_review_queue as open_queue
    return open_queue(window, path, index)


def open_review_target(window, target):
    """Open one target mapping (detection_file, frames and IDs) on the GUI thread."""
    from core.review_queue import normalize_target
    from ui.review_queue import navigate_target
    return navigate_target(window, normalize_target(target, Path.cwd()))


def queue_from_args(argv):
    parser=argparse.ArgumentParser(add_help=False)
    parser.add_argument('--review-queue',type=Path)
    parser.add_argument('--review-index',type=int,default=0)
    args,_=parser.parse_known_args(argv)
    default=application_data_root()/'review_queue.csv'
    return args.review_queue or (default if default.is_file() else None),args.review_index


def install(window, argv):
    path,index=queue_from_args(argv)
    if path is not None:
        try:
            return open_review_queue(window,path,index)
        except (OSError, ValueError) as exc:
            from PySide6.QtWidgets import QMessageBox
            QMessageBox.warning(window,'Cannot read review queue',str(exc))
    return None
