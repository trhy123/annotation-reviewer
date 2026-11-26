"""Compare manually reviewed observation pairs, never using ID counts as truth."""
import argparse
from collections import Counter
import contextlib
import json
from pathlib import Path
import sqlite3


def read_rows(path):
    with contextlib.closing(sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro', uri=True)) as db:
        return [json.loads(row[0]) for row in db.execute('SELECT data FROM preview_rows')]


def compare(review_dir, labels_path, ablation, output):
    labels = json.loads(Path(labels_path).read_text(encoding='utf-8'))
    results = []
    for clip, entries in labels['labels'].items():
        review = json.loads((Path(review_dir)/(clip+'.json')).read_text(encoding='utf-8'))
        baseline = read_rows(review['baseline_result'])
        indexed = {(int(row['frame']), int(row['track_id'])): row for row in baseline if row['detected']==1}
        variants = {}
        for summary in sorted((Path(ablation)/clip).glob('*.json')):
            data = json.loads(summary.read_text(encoding='utf-8'))
            rows = read_rows(data['result']['result_path'])
            variants[summary.stem] = {(int(row['frame']), int(row['raw_det_index'])): int(row['track_id'])
                for row in rows if row['detected']==1 and row.get('raw_det_index', -1)>=0}
        for identity, annotation in zip(review['identities'], entries, strict=True):
            if annotation['label'] not in ('same', 'different', 'uncertain'):
                raise ValueError('Unknown identity label')
            source = [indexed.get((identity[key], identity['track_id'])) for key in ('previous_frame', 'frame')]
            pair = [(int(row['frame']), int(row['raw_det_index'])) if row else None for row in source]
            item = dict(clip=clip, identity=identity, annotation=annotation, observations=pair, variants={})
            for name, lookup in variants.items():
                tracks = [lookup.get(key) for key in pair]
                if annotation['label']=='uncertain':
                    outcome = 'unscored_uncertain'
                elif None in tracks:
                    outcome = 'missing_observation'
                elif tracks[0]==tracks[1]:
                    outcome = 'correct_same' if annotation['label']=='same' else 'incorrect_link'
                else:
                    outcome = 'fragmented_same' if annotation['label']=='same' else 'correct_separation'
                item['variants'][name] = dict(track_ids=tracks, outcome=outcome)
            results.append(item)
    counts = {name: dict(Counter(item['variants'][name]['outcome'] for item in results)) for name in variants}
    report = dict(method=labels['method'], limitations=labels['limitations'], counts=counts, pairs=results)
    destination = Path(output)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open('x', encoding='utf-8') as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
    print(json.dumps(counts, ensure_ascii=False))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--review', required=True)
    parser.add_argument('--labels', required=True)
    parser.add_argument('--ablation', required=True)
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    compare(args.review, args.labels, args.ablation, args.output)
