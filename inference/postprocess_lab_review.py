"""Build frame-aligned contact sheets for human identity review (no auto labels)."""
import argparse
import contextlib
import json
from pathlib import Path
import sqlite3

import cv2
import numpy as np

from media.video_frame_reader import OrdinalVideoCapture


def build_sheet(summary_path, output):
    summary = json.loads(Path(summary_path).read_text(encoding='utf-8'))
    clip, result = summary['clip'], summary['result']
    with contextlib.closing(sqlite3.connect(result['result_path'])) as db:
        rows = [json.loads(r[0]) for r in db.execute('SELECT data FROM preview_rows WHERE frame BETWEEN ? AND ?',
                                                    (clip['start'],clip['end']))]
        events = [json.loads(e[0]) for e in db.execute('SELECT data FROM postprocess_events WHERE frame BETWEEN ? AND ?',
                                                      (clip['start'],clip['end']))]
    tracks = {}
    for row in rows:
        if row['detected']==1 and row['class'] in ('bee','hornet'):
            tracks.setdefault(int(row['track_id']), {})[int(row['frame'])] = row
    candidates, used = [], set()
    # One recovery and two well-observed control trajectories per clip.
    for event in sorted(events, key=lambda e:e.get('gap_frames',0), reverse=True):
        sid = event['track_id']
        if event.get('gap_frames',0)>0 and sid in tracks and event.get('previous_frame',0)>=clip['start']:
            candidates.append((sid, event['previous_frame'], event['frame'], 'gap-recovery'))
            used.add(sid)
            break
    for sid, observations in sorted(tracks.items(), key=lambda item:len(item[1]), reverse=True):
        if sid in used or len(observations)<6:
            continue
        times = sorted(observations)
        middle = len(times)//2
        candidates.append((sid, times[max(0,middle-2)], times[middle], 'observed-control'))
        used.add(sid)
        if len(candidates)==3:
            break
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    reader = OrdinalVideoCapture(clip['video'])
    sheet = np.full((len(candidates)*232+36, 6*224, 3), 245, np.uint8)
    cv2.putText(sheet, clip['clip_id']+' baseline / green=postprocess; review identities, not smoothness',
                (8,24), cv2.FONT_HERSHEY_SIMPLEX, .53, (0,0,0), 1, cv2.LINE_AA)
    reviews = []
    try:
        for index, (sid, previous, current, kind) in enumerate(candidates):
            times = [max(clip['start'],previous-2), previous-1, previous, current,
                     min(clip['end'],current+1), min(clip['end'],current+3)]
            times = [max(clip['start'],min(clip['end'],f)) for f in times]
            selected = [tracks[sid][f] for f in times if f in tracks[sid]]
            if not selected:
                continue
            x1 = max(0, int(min(r['x1'] for r in selected)-50))
            y1 = max(0, int(min(r['y1'] for r in selected)-50))
            x2 = int(max(r['x2'] for r in selected)+50)
            y2 = int(max(r['y2'] for r in selected)+50)
            for column, frame in enumerate(times):
                image = reader.read_frame(frame)
                if image is None:
                    raise RuntimeError(f'Cannot decode review frame {frame}')
                image = image.copy()
                row = tracks[sid].get(frame)
                if row:
                    cv2.rectangle(image, (int(row['x1']),int(row['y1'])), (int(row['x2']),int(row['y2'])), (0,255,0), 1)
                crop = image[y1:min(y2,image.shape[0]),x1:min(x2,image.shape[1])]
                h,w = crop.shape[:2]
                scale = min(216/w,190/h)
                crop = cv2.resize(crop,(max(1,round(w*scale)),max(1,round(h*scale))))
                top, left = 36+index*232+20, column*224+4
                sheet[top:top+crop.shape[0],left:left+crop.shape[1]] = crop
                raw = str(int(row['raw_track_id'])) if row else '-'
                text = f'ID {sid} f{frame} raw {raw}'
                cv2.putText(sheet, text, (left,top-5), cv2.FONT_HERSHEY_SIMPLEX,.39,(0,0,0),1,cv2.LINE_AA)
            cv2.putText(sheet, kind, (8,36+(index+1)*232-6),cv2.FONT_HERSHEY_SIMPLEX,.42,(0,0,0),1,cv2.LINE_AA)
            reviews.append(dict(track_id=sid, previous_frame=previous, frame=current, sampled_frames=times,
                                selection=kind, label=None, notes=''))
    finally:
        reader.release()
    path = output/(clip['clip_id']+'.png')
    cv2.imencode('.png',sheet)[1].tofile(str(path))
    record = dict(clip=clip, sheet=str(path), baseline_result=result['result_path'],
                  labels_allowed=['same','different','uncertain'], review_state='unreviewed', identities=reviews)
    (output/(clip['clip_id']+'.json')).write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding='utf-8')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ablation',required=True)
    parser.add_argument('--output',required=True)
    args=parser.parse_args()
    for path in sorted(Path(args.ablation).glob('clip-*/baseline.json')):
        build_sheet(path,args.output)
        print(path.parent.name,flush=True)
