"""File-local diagnostics shared by settings, languages and inference presets."""
import logging
from pathlib import Path
import stat


problems = {}


def report(path, error):
    detail = f"{Path(path).absolute()} — {type(error).__name__}: {error}"
    if detail not in problems:
        problems[detail] = None
        logging.getLogger(__name__).warning("%s", detail)


def json_files(folder):
    """Ignore Finder sidecars, directories, links and special files before opening."""
    try:
        paths = list(folder.iterdir())
    except FileNotFoundError:
        return  # An optional directory, e.g. presets_detection.
    except OSError as exc:
        report(folder, exc)
        return
    for path in paths:
        if path.name.startswith("._") or path.suffix.casefold() != ".json":
            continue
        try:
            if stat.S_ISREG(path.lstat().st_mode):
                yield path
        except OSError as exc:
            report(path, exc)
