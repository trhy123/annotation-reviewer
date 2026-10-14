"""Session-only operation drafts, isolated by video and independent of edit History."""
import copy
import os
from pathlib import Path
from uuid import uuid4
from core.reviewer_core import ranges_to_text
from media.video_timeline import UnresolvedPicture


class OperationStash:
    def __init__(self):
        self.videos = {}

    @staticmethod
    def video_key(video):
        return os.path.normcase(str(Path(video).resolve())) if video else ''

    def entries(self, video):
        return self.videos.setdefault(self.video_key(video), [])

    def add(self, video, draft, timeline=None):
        if not video:
            raise ValueError('Open a video before storing an operation.')
        entry = copy.deepcopy(draft)
        entry['key'] = uuid4().hex
        frames = ({int(frame) for interval in entry.get('ranges',[]) for frame in interval}
                  if not entry.get('all_frames') else set())
        if entry.get('last_frame') is not None:
            frames.add(int(entry['last_frame']))
        for group in ('anchors','swap'):
            for values in entry.get(group,{}).values():
                if str(values.get('frame','')).strip():
                    try:
                        frames.add(int(values['frame']))
                    except ValueError:
                        pass  # Incomplete text is a draft, not an executed annotation.
        entry['picture_refs'] = {frame:timeline.reference(frame) for frame in frames} if timeline else {}
        self.entries(video).append(entry)
        return entry

    def record_point(self, entry, frame, *, connect=False, timeline=None):
        if entry.get('invalid'):
            raise ValueError(entry['invalid'])
        frame = int(frame)
        last = int(entry.get('last_frame',entry['ranges'][-1][1]))
        old_text = entry.get('range_text','')
        intervals = sorted([*entry.get('ranges',[]), (min(last,frame),max(last,frame)) if connect else (frame,frame)])
        ranges = []
        for a,b in intervals:
            if ranges and a <= ranges[-1][1]+1:
                ranges[-1] = (ranges[-1][0],max(ranges[-1][1],b))
            else:
                ranges.append((a,b))
        refs = entry.get('picture_refs',{})
        frames = {frame, *(point for interval in ranges for point in interval)}
        references = {point:refs[point] if point in refs else timeline.reference(point) for point in frames} if timeline else {}
        auto_name = entry.get('auto_name',entry.get('name') == (entry.get('id_text','').strip() or 'Range')+' · '+old_text)
        entry.update(ranges=ranges,range_text=ranges_to_text(ranges),all_frames=False,
                     last_frame=frame,anchors={},swap={},picture_refs=references,auto_name=auto_name)
        if auto_name:
            entry['name'] = (entry.get('id_text','').strip() or 'Range')+' · '+entry['range_text']

    def remove(self, video, key):
        entries = self.entries(video)
        entries[:] = [entry for entry in entries if entry['key'] != key]

    def reconcile(self, video, mapper, total_frames):
        for entry in self.entries(video):
            try:
                resolved = {frame:mapper(ref) for frame,ref in entry.get('picture_refs',{}).items()}
                intervals = ([(1,int(total_frames))] if entry.get('all_frames') else
                             [(resolved.get(int(a),int(a)),resolved.get(int(b),int(b))) for a,b in entry.get('ranges',[])])
                changes = []
                for group in ('anchors','swap'):
                    for values in entry.get(group,{}).values():
                        if str(values.get('frame','')).strip():
                            try:
                                old = int(values['frame'])
                            except ValueError:
                                continue
                            changes.append((values,resolved.get(old,old)))
                entry['ranges'] = intervals
                entry['range_text'] = ranges_to_text(intervals)
                if entry.get('last_frame') is not None:
                    entry['last_frame'] = resolved.get(entry['last_frame'],entry['last_frame'])
                if entry.get('auto_name'):
                    entry['name'] = (entry.get('id_text','').strip() or 'Range')+' · '+entry['range_text']
                for values,frame in changes:
                    values['frame'] = str(frame)
                entry['picture_refs'] = {}
                entry.pop('invalid',None)
            except UnresolvedPicture:
                entry['invalid'] = 'Endpoint picture identity is unavailable; store the draft again.'
