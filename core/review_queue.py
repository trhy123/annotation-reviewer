"""CSV targets for optional review navigation; no GUI or inference dependencies."""
from pathlib import Path
import csv
import math
import re

from core.boutlist_fields import ANNOTATION_FILE_COLUMNS, annotation_file_value

STATUS_TEXT={'normal':'Normal','corrected':'Fixed','pending':'Pending','deferred':'Deferred'}
PHASE_TEXT={'baseline':'Baseline','stimulus':'Stimulus'}


def integer(value, name, minimum=0):
    number=float(value)
    if not math.isfinite(number) or not number.is_integer() or number<minimum:
        raise ValueError(f'{name} must be an integer >= {minimum}: {value}')
    return int(number)


def target_ids(row):
    values=[]
    for field in ('track_id','other_track_id','target_ids'):
        for value in re.split(r'[,，;\s]+',str(row.get(field) or '').strip()):
            if not value:continue
            number=integer(value,field)
            if number not in values:values.append(number)
    return values


def normalize_target(target, base):
    def resolve(value):
        path = Path(str(value).strip()).expanduser()
        return str((path if path.is_absolute() else base/path).resolve())

    row = dict(target)
    source = annotation_file_value({field: resolve(row[field]) for field in ANNOTATION_FILE_COLUMNS
                                    if str(row.get(field) or '').strip()})
    for name in ANNOTATION_FILE_COLUMNS[1:]:
        row.pop(name, None)
    if not source and not (row.get('bout_id') or row.get('trial_id')):
        raise ValueError('Review target requires a bout ID or annotation_file.')
    for field,value in (('annotation_file',source),('origin_video_file',row.get('origin_video_file')),
                        ('manual_track_file',row.get('manual_track_file') or row.get('trk_file')),
                        ('raw_cache',row.get('raw_cache')),
                        ('boutlist_file',row.get('boutlist_file') or row.get('boutlist_path'))):
        if value:
            row[field] = value if field == 'annotation_file' else resolve(value)
    row['start_frame']=str(integer(row.get('start_frame') or row.get('frame') or 1,'start_frame',1))
    row['end_frame']=str(integer(row.get('end_frame') or row['start_frame'],'end_frame',1))
    if int(row['end_frame'])<int(row['start_frame']):raise ValueError('end_frame precedes start_frame.')
    row['status']=row.get('status') or 'pending'
    if row.get('bout_id') is not None: row['bout_id']=str(row['bout_id']).strip()
    target_ids(row)
    return row


def read_queue(path):
    path=Path(path).resolve()
    with path.open(encoding='utf-8-sig',newline='') as stream:
        reader=csv.DictReader(stream)
        if not {'bout_id', 'trial_id', *ANNOTATION_FILE_COLUMNS}.intersection(reader.fieldnames or []):
            raise ValueError('Review queue requires a bout ID or annotation_file column.')
        return [normalize_target(row,path.parent) for row in reader if any(row.values())]
