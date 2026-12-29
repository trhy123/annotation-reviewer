"""Read a Script package as data. Never execute Python from the package."""
from collections import Counter, defaultdict
import json
import math
from pathlib import Path

from examples.analysis_example.reproduce import annotation_counts, apply_delta, digest, starting_boxes
from examples.analysis_example.utils.readers import _metadata_sqlite


class Replay:
    def __init__(self, folder, check=lambda: None, *, baseline=None):
        self.folder = Path(folder).resolve(strict=True)
        if self.folder.is_file() and self.folder.suffix.lower() == '.zip':
            from tempfile import TemporaryDirectory
            from zipfile import ZipFile
            with ZipFile(self.folder) as archive, TemporaryDirectory() as tmp:
                self._load(Path(tmp).resolve(), check, baseline, archive)
        else:
            self._load(self.folder, check, baseline)

    def _load(self, root, check, baseline, archive=None):

        def local(name):
            path = (root / name).resolve(strict=True)
            if not path.is_relative_to(root) or not path.is_file():
                raise ValueError('Invalid package path.')
            return path

        def data(name):
            return json.loads(local(name).read_text(encoding='utf8'))

        if archive:
            # Read by name and write only fixed data paths. Never extract supplied paths or scripts.
            import hashlib
            entries = archive.namelist()
            manifests = [n for n in entries if n == 'manifest.json' or n.endswith('/manifest.json')]
            if len(manifests) != 1 or len(entries) != len(set(entries)):
                raise ValueError('Expected one unambiguous Script package.')
            prefix = manifests[0][:-len('manifest.json')]
            manifest = json.loads(archive.read(manifests[0]))
            needed = {'analysis_config.json', 'inputs/history.json', 'inputs/reviewed.sqlite',
                      'reference_results/quality.json'}
        else:
            manifest = data('manifest.json')
        for subdir, files in [('', manifest['inputs']), ('reference_results/', manifest['reference'])]:
            for name, expected in files.items():
                check()
                entry = subdir + name
                if archive:
                    from contextlib import nullcontext
                    target = root / entry
                    if entry in needed:
                        target.parent.mkdir(exist_ok=True)
                    sha = hashlib.sha256()
                    with archive.open(prefix + entry) as src, (target.open('xb') if entry in needed else nullcontext()) as dest:
                        for block in iter(lambda: src.read(1024 * 1024), b''):
                            check()
                            sha.update(block)
                            if dest:
                                dest.write(block)
                    actual = sha.hexdigest()
                else:
                    actual = digest(local(entry))
                if actual != expected:
                    raise ValueError('Package file changed: ' + name)
        required = {'analysis_config.json', 'inputs/reviewed.sqlite'}
        config = data('analysis_config.json')
        if config['schema'] != 1 or config['mode'] not in ('history', 'saves', 'reviewed'):
            raise ValueError('Unsupported Script package.')
        self.mode = config['mode']
        if self.mode != 'reviewed':
            required.add('inputs/history.json')
        if not required.issubset(manifest['inputs']):
            raise ValueError('Missing package checksums.')
        self.quality = (data('reference_results/quality.json')
                        if 'quality.json' in manifest['reference'] else {})
        rows, meta = _metadata_sqlite(local('inputs/reviewed.sqlite'))
        check()
        self.video = meta.get('info_video') or {}
        expected = annotation_counts(rows)
        self.frames = sorted(set(map(int, rows.frame)))
        if not self.frames:
            raise ValueError('Empty package.')
        if not isinstance(self.video, dict) or not isinstance(self.quality, dict):
            raise ValueError('Invalid video or quality metadata.')
        timeline = meta.get('geometry_timeline') or self.video.get('geometry_timeline') or {}
        roi = meta.get('inference_roi') or {}
        self.fingerprint = (timeline.get('video_sample_sha256') or
                            (roi.get('video') or {}).get('video_sample_sha256'))
        audit = data('inputs/history.json') if self.mode != 'reviewed' else {}
        self.steps = audit.get('steps', [])
        if baseline and not self.steps:
            raise ValueError('The package has no starting history.')
        self.prior = int(audit.get('prior_history', 0))
        self.skips = {}
        self.changes = []
        self.deltas = []
        self.by_frame = defaultdict(Counter)
        start = starting_boxes(audit, config, baseline) if self.steps else expected
        self.baseline_verified = baseline is not None
        for key, count in start.items():
            if type(count) is not int or count <= 0:
                raise ValueError('Invalid baseline.')
            self.by_frame[self.frame_number(key)][key] = count
        state = start.copy()
        for index, step in enumerate(self.steps):
            check()
            reason = apply_delta(state, step)
            if reason:
                self.skips[index] = reason
            # Index changes while loading. Frame scrubbing must not scan a whole range edit.
            delta = defaultdict(dict)
            if not reason and step['operation'] != 'baseline':
                for side, sign in [('remove', -1), ('add', 1)]:
                    for key, count in step.pop(side).items():
                        frame = delta[self.frame_number(key)]
                        frame[key] = frame.get(key, 0) + sign * count
            self.deltas.append(delta)
            self.changes.append(sorted(delta))
        self.missing = sum((expected - state).values())
        self.extra = sum((state - expected).values())
        self.matches = not (self.missing or self.extra) if self.steps else None
        incomplete = (self.prior or audit.get('journal_gap') or audit.get('manual_snapshots')
                      or audit.get('camera_snapshots') or any(r not in ('outside_scope', 'no_change_in_scope')
                                                             for r in self.skips.values()))
        self.coverage = ('unavailable' if not self.steps else 'partial' if incomplete else
                         'recorded_steps_with_warnings' if audit.get('update_count_differences') else 'recorded_steps')
        self.frames = sorted(set(self.frames).union(self.by_frame, *self.changes))
        self.position = 0

    @staticmethod
    def frame_number(key):
        f, label, tid, x, y, w, h, keep, *extra = json.loads(key)
        if len(extra)>1 or (extra and not isinstance(extra[0],str)):
            raise ValueError('Invalid replay pose.')
        if type(f) is not int or not 1 <= f <= 2147483647 or not isinstance(label, str) or any(
                v is not None and (not math.isfinite(v) or abs(v) > 1e12) for v in (x, y, w, h)):
            raise ValueError('Invalid replay row.')
        return f

    def seek(self, position):
        if not 0 <= position <= len(self.steps):
            raise IndexError(position)
        while self.position != position:
            reverse = position < self.position
            index = self.position - 1 if reverse else self.position
            for f, changes in self.deltas[index].items():
                frame = self.by_frame[f]
                for key, count in changes.items():
                    frame[key] += -count if reverse else count
                    if not frame[key]:
                        del frame[key]
            self.position += -1 if reverse else 1

    def view(self, frame):
        after = self.by_frame.get(frame, Counter())
        before = after.copy()
        index = self.position - 1
        if index >= 0:
            before.subtract(self.deltas[index].get(frame, {}))
        return before, after
