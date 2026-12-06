"""Publish and verify the CSV and metadata for one annotation snapshot."""

import hashlib
import json
import os
from pathlib import Path
import shutil
from tempfile import NamedTemporaryFile
from threading import Lock


_publish_lock = Lock()


def csv_sha256(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def read_csv_sidecar(path, csv_stream):
    sidecar = path.with_suffix('.metadata.json')
    if not sidecar.is_file():
        return None
    with sidecar.open(encoding='utf-8-sig') as stream:
        values = json.load(stream)
    if not isinstance(values, dict):
        raise ValueError('The CSV metadata sidecar must contain a JSON object.')
    if 'csv_sha256' in values:
        digest = hashlib.file_digest(csv_stream, 'sha256').hexdigest()
        csv_stream.seek(0)
        if digest != values['csv_sha256']:
            raise ValueError('CSV and metadata JSON belong to different exports.')
    return values


def publish_csv_pair(csv_path, metadata_path, staged_csv, staged_metadata, digest):
    """Restore the old CSV on a second-replace failure. Readers also verify the digest."""
    with _publish_lock:
        backup = None
        retain_backup = False
        try:
            if csv_path.is_file():
                with NamedTemporaryFile(prefix=f'.{csv_path.name}.', suffix='.bak',
                                        dir=csv_path.parent, delete=False) as stream:
                    backup = Path(stream.name)
                    with csv_path.open('rb') as original:
                        shutil.copyfileobj(original, stream)
                    stream.flush()
                    os.fsync(stream.fileno())
            os.replace(staged_csv, csv_path)
            try:
                os.replace(staged_metadata, metadata_path)
            except OSError:
                try:
                    if csv_sha256(csv_path) != digest:
                        raise OSError('CSV changed while metadata was being published')
                    if backup is None:
                        csv_path.unlink()
                    else:
                        os.replace(backup, csv_path)
                except OSError as rollback_error:
                    retain_backup = True
                    raise OSError(f'Could not restore the original CSV. Backup file: {backup}') from rollback_error
                raise
        finally:
            if backup is not None and not retain_backup:
                backup.unlink(missing_ok=True)
