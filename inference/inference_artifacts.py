"""Readable run names and bounded discovery of inference results."""
from datetime import datetime
import json
import hashlib
from pathlib import Path
import re


RESULT_SUFFIXES = ("_inference", "_annotations", "_detections", "_detection")
RESULT_SUFFIX_PATTERN = r"_(?:inference|annotations|detections?)"


def identical_video_content(first, second):
    first, second = Path(first).resolve(), Path(second).resolve()
    if not first.is_file() or not second.is_file() or first.stat().st_size != second.stat().st_size:
        return False
    if first == second:
        return True
    def digest(path):
        result = hashlib.sha256()
        with path.open('rb') as stream:
            for chunk in iter(lambda: stream.read(4*1024*1024), b''):
                result.update(chunk)
        return result.digest()
    return digest(first) == digest(second)


def clean_video_stem(path):
    stem = re.sub(r"_gui(?:_\d{8}_\d{6})?", "", Path(path).stem, flags=re.IGNORECASE)
    return re.sub(RESULT_SUFFIX_PATTERN + r"(?:_.*)?$", "", stem, flags=re.IGNORECASE) or "annotations"


def create_run_directory(output, video):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    stem = f"{clean_video_stem(video)[:60]}_inference_{datetime.now():%Y%m%d_%H%M%S}"
    for index in range(10000):
        path = output / (stem if index == 0 else f"{stem}_{index + 1}")
        try:
            path.mkdir()
            return path
        except FileExistsError:
            continue
    raise FileExistsError("Too many inference runs with the same timestamp.")


def final_result_files(folder, *, nested=False):
    folder = Path(folder)
    candidates = [p for pattern in ("*.csv", "*.sqlite", "*.sqlite3", "*.db") for p in folder.glob(pattern)]
    if nested:
        candidates.extend(p for pattern in ("*/*.csv", "*/*.sqlite", "*/*.sqlite3", "*/*.db") for p in folder.glob(pattern))
    results = []
    for path in candidates:
        name = path.name.lower()
        if not path.is_file() or any(marker in name for marker in (".partial.", ".tmp.", "_partial_inference", "_partial_detection")):
            continue
        if path.suffix.lower() != '.csv':
            from core.annotation_store import is_result_database, metadata
            if not is_result_database(path) or metadata(path).get('state') != 'complete' or metadata(path).get('has_reviewed') is False:
                continue
        sidecar = path.with_suffix(".metadata.json")
        if sidecar.is_file():
            try:
                if json.loads(sidecar.read_text(encoding="utf-8")).get("state") != "complete":
                    continue
            except (OSError, ValueError):
                continue
        results.append(path)
    return sorted(results, key=lambda p: (p.stat().st_mtime, p.name.casefold()), reverse=True)


def matching_results(video, folders):
    video = Path(video)
    stem = clean_video_stem(video).casefold()
    found = {}
    for folder in folders:
        for path in final_result_files(folder, nested=True):
            sidecar = path.with_suffix(".metadata.json")
            if path.suffix.lower() != '.csv':
                from core.annotation_store import metadata
                recorded = metadata(path).get('video', '')
                matches = bool(recorded) and Path(recorded).name.casefold() == video.name.casefold()
            elif sidecar.is_file():
                try:
                    recorded = json.loads(sidecar.read_text(encoding="utf-8")).get("video", "")
                except (OSError, ValueError):
                    continue
                matches = bool(recorded) and Path(recorded).name.casefold() == video.name.casefold()
            else:
                matches = path.stem.casefold().startswith(tuple(stem + suffix for suffix in RESULT_SUFFIXES))
            if matches:
                found[str(path.resolve()).casefold()] = path
    return sorted(found.values(), key=lambda p: (p.stat().st_mtime, p.name.casefold()), reverse=True)
