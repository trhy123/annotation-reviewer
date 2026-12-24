"""Read BORIS media observations without opening their media or running project code."""
from collections import Counter
import json
import math
from pathlib import Path


def load_project(path):
    project = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    if (not isinstance(project, dict) or not isinstance(project.get('behaviors_conf'), dict)
            or not isinstance(project.get('observations'), dict) or not project['observations']):
        raise ValueError('Expected a BORIS project with observations.')
    return project


def media_name(obs):
    players = obs.get('file', {})
    if obs.get('type') != 'MEDIA' or not isinstance(players, dict):
        return ''
    files = players.get('1', [])
    if (not isinstance(files, list) or len(files) != 1
            or any(v for k, v in players.items() if k != '1')):
        return ''
    return str(files[0]).replace('\\', '/').split('/')[-1]


def read_events(project, observation, source, *, to_frame, total, duration, by_frame=False):
    """Pair state transitions in source order, matching BORIS events_start_stop."""
    obs = project['observations'][observation]
    if not media_name(obs):
        raise ValueError('Choose a single-video BORIS media observation.')
    info = obs.get('media_info', {})
    if obs.get('media_creation_date_as_offset') or float(info.get('offset', {}).get('1', 0)):
        raise ValueError('This observation requires a separate media time mapping.')
    media = obs['file']['1'][0]
    length = float(info.get('length', {}).get(media, 0))
    if length and (not math.isfinite(length) or abs(length-duration) > .1):
        raise ValueError('The observation duration differs from the video. Check the source.')
    offset = float(obs.get('time offset', 0))
    types = {item['code']:item['type'] for item in project['behaviors_conf'].values()}
    pending, events = {}, []
    differences = 0
    for index, raw in enumerate(obs['events']):
        if not isinstance(raw, list) or len(raw) not in (5, 6):
            raise ValueError('Invalid BORIS event record.')
        time, subject, code, modifier, comment = raw[:5]
        kind = types.get(code)
        if kind not in ('Point event','State event','Point event with coding map','State event with coding map'):
            raise ValueError('Unknown BORIS behavior or event type.')
        seconds = float(time)-offset
        if not 0 <= seconds < duration:
            raise ValueError('Event time outside this video.')
        frame = to_frame(seconds)
        frame0 = raw[5] if len(raw) == 6 else None
        if type(frame0) is int and frame0 >= 0:
            differences += frame0+1 != frame
            if by_frame:
                frame = frame0+1
        elif by_frame:
            raise ValueError('Missing BORIS frame index. Use event times.')
        if not 1 <= frame <= total:
            raise ValueError('Event frame outside this video.')
        key = subject, code, modifier
        start, first, begin = frame, raw, index
        if kind.startswith('State'):
            if key not in pending:
                pending[key] = frame, raw, index
                continue
            start, first, begin = pending.pop(key)
            if frame < start or float(raw[0]) < float(first[0]):
                raise ValueError('BORIS state ends before it starts.')
        notes = [subject, modifier, first[4]]
        if index != begin and comment != first[4]:
            notes.append(comment)
        origin = dict(project=Path(source).name, observation=observation, media=media,
                      behavior=code, kind=kind, subject=subject, modifier=modifier,
                      alignment='frame' if by_frame else 'time', offset=offset,
                      indices=[begin] if begin==index else [begin,index],
                      records=[first] if begin==index else [first,raw])
        event = dict(type='BORIS · '+code, start=start, end=frame, boris=origin)
        note = ' · '.join(str(v) for v in notes if v)
        if note:
            event['note'] = note
        events.append(event)
    if pending:
        raise ValueError('Unpaired BORIS state events. Check the observation before importing.')
    return events, differences


def additions(existing, incoming):
    """Preserve manual edits and the multiplicity of identical observations."""
    def key(event):
        data = event['boris']
        return json.dumps([data.get(k) for k in ('observation','media','records')], ensure_ascii=False)
    counts = Counter(key(e) for e in existing if isinstance(e.get('boris'), dict))
    new = []
    for event in incoming:
        k = key(event)
        if counts[k]:
            counts[k] -= 1
        else:
            new.append(event)
    return new
