"""Bind queue results to the original CSV row without replacing unrelated edits."""
import csv
import os
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QLockFile

from app.config import resolve_boutlist_path, update_boutlist_cells_preserve_text


def batch_source(path, index, row, mapping=None):
    mapping = mapping or {}
    video_key = mapping.get('origin_video_file') or 'origin_video_file'
    name = str(row.get(video_key, '')).strip()
    if not name:
        raise ValueError(f'Missing video in row {index + 1}')
    roi = str(row.get(mapping.get('roi_file') or 'roi_file', '')).strip()
    return dict(path=str(path), index=int(index), video_key=video_key, name=name,
                annotation_key=mapping.get('annotation_file') or 'annotation_file',
                roi=str(resolve_boutlist_path(roi, path)) if roi else '')


def record_result(source, field, result):
    path = Path(source['path'])
    result = Path(result).resolve(strict=True)
    lock = QLockFile(str(path) + '.batch.lock')
    if not lock.tryLock(5000):
        raise OSError(f'Boutlist is busy: {path}')
    tmp = path.with_name(f'.{path.name}.{uuid4().hex}.tmp')
    try:
        data = path.read_bytes()
        tmp.write_bytes(data)
        with tmp.open(encoding='utf-8-sig', newline='') as file:
            row = list(csv.DictReader(file))[source['index']]
        if row[source['video_key']].strip() != source['name']:
            raise ValueError('Boutlist row changed during the job.')
        key = source['annotation_key'] if field == 'annotation_file' else field
        update_boutlist_cells_preserve_text(tmp, source['index'], {key: str(result)})
        if path.read_bytes() != data:
            raise ValueError('Boutlist changed while saving.')
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
        lock.unlock()
