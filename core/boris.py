"""Read BORIS media observations without opening their media or running project code."""
from collections import Counter
import json
import math
import re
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


def name_pattern(text, regex):
    """Match the complete original name. Each wildcard captures one pairing field."""
    if not regex:
        text = re.escape(text).replace(r'\*','(.*?)').replace(r'\?','(.)')
    try:
        return re.compile(text)
    except (re.error,OverflowError,RecursionError):
        raise ValueError('Invalid regex') from None


def point_pairs(reference, start, end, regex):
    """Pair only alternating endpoints within a subject, modifier and capture group."""
    begin, finish = name_pattern(start,regex), name_pattern(end,regex)
    if begin.groups != finish.groups:
        raise ValueError('Use the same number of captures in both patterns.')
    pending, pairs, skipped = {}, [], []
    for event in sorted(reference,key=lambda e:e['start']):
        source = event['boris']
        if not source['kind'].startswith('Point'):
            continue
        a = begin.fullmatch(source['behavior'])
        b = finish.fullmatch(source['behavior'])
        if a and b:
            raise ValueError('Start and end patterns overlap.')
        if not (a or b):
            continue
        key = source['subject'], source['modifier'], (a or b).groups()
        if a:
            pending.setdefault(key,[]).append(event)
        else:
            starts = pending.pop(key,[])
            if len(starts)==1:
                pairs.append((starts[0],event))
            else:
                skipped.extend(starts)
                skipped.append(event)
    for starts in pending.values():
        skipped.extend(starts)
    return pairs, skipped


def interval_event(first, last, target):
    item = dict(type=target,start=first['start'],end=last['end'])
    if item['start'] == item['end']:
        item['event_kind'] = 'interval'
    data = first['boris']
    comments = dict.fromkeys((data['records'][0][4],last['boris']['records'][0][4]))
    note = ' · '.join(str(v) for v in (data['subject'],data['modifier'],*comments) if v)
    if note:
        item['note'] = note
    return item


def split_states(reference, pattern, regex, start_type, end_type):
    """Keep the two original transition frames, each with its own BORIS comment."""
    expression = name_pattern(pattern, regex)
    for event in reference:
        data = event['boris']
        if not data['kind'].startswith('State') or not expression.fullmatch(data['behavior']):
            continue
        points = []
        for frame, target, record in zip((event['start'], event['end']), (start_type, end_type),
                                         data['records'], strict=True):
            point = dict(type=target, start=frame, end=frame)
            note = ' · '.join(str(v) for v in (data['subject'], data['modifier'], record[4]) if v)
            if note:
                point['note'] = note
            points.append(point)
        yield event, points


def matched_events(reference, mapping, existing):
    """Map chosen references without copying project metadata."""
    items = []
    for event in reference:
        target = mapping.get(event['type'])
        if target:
            item = dict(type=target,start=event['start'],end=event['end'])
            if item['start']==item['end'] and event.get('boris',{}).get('kind','').startswith('State'):
                item['event_kind'] = 'interval'
            if event.get('note'):
                item['note'] = event['note']
            items.append(item)
    return new_events(items,existing)


def new_events(items, existing):
    """Skip existing records while preserving multiplicity."""
    def key(event):
        return event['type'], event['start'], event['end'], event.get('note',''), event.get('event_kind'), tuple(event.get('ids', ()))
    counts = Counter(key(e) for e in existing)
    new = []
    for item in items:
        k = key(item)
        if counts[k]:
            counts[k] -= 1
        else:
            new.append(item)
    return new
