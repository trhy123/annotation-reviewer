"""Readable run names and bounded discovery of final detection results."""
from datetime import datetime
import json
from pathlib import Path
import re


def clean_video_stem(path):
    stem = re.sub(r"_gui(?:_\d{8}_\d{6})?", "", Path(path).stem, flags=re.IGNORECASE)
    return re.sub(r"_detections?(_.*)?$", "", stem, flags=re.IGNORECASE) or "annotations"


def create_run_directory(output, video):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    stem = f"{clean_video_stem(video)[:60]}_detections_{datetime.now():%Y%m%d_%H%M%S}"
    for index in range(10000):
        path = output / (stem if index == 0 else f"{stem}_{index + 1}")
        try:
            path.mkdir()
            return path
        except FileExistsError:
            continue
    raise FileExistsError("Too many detection runs with the same timestamp.")


def final_result_csvs(folder, *, nested=False):
    folder = Path(folder)
    candidates = list(folder.glob("*.csv"))
    if nested:
        candidates.extend(folder.glob("*/*.csv"))
    results = []
    for path in candidates:
        name = path.name.lower()
        if not path.is_file() or any(marker in name for marker in (".partial.", ".tmp.", "_partial_detection")):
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
        for path in final_result_csvs(folder, nested=True):
            sidecar = path.with_suffix(".metadata.json")
            if sidecar.is_file():
                try:
                    recorded = json.loads(sidecar.read_text(encoding="utf-8")).get("video", "")
                except (OSError, ValueError):
                    continue
                matches = bool(recorded) and Path(recorded).name.casefold() == video.name.casefold()
            else:
                matches = path.stem.casefold().startswith(stem + "_detections")
            if matches:
                found[str(path.resolve()).casefold()] = path
    return sorted(found.values(), key=lambda p: (p.stat().st_mtime, p.name.casefold()), reverse=True)
