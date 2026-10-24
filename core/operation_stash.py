"""Operation drafts and bounded input snapshots, isolated by video."""
import copy
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4
from core.reviewer_core import ranges_to_text
from media.video_timeline import UnresolvedPicture


def operation_parts(draft):
    """Identity/text slots stay separate from the draft's common frame scope."""
    if 'parts' in draft:return copy.deepcopy(draft['parts'])
    values=draft.get('input_values',{});source=draft.get('source','range')
    if source=='merge':
        merge=draft.get('merge',{})
        pairs=[('Target',values.get('target',merge.get('target',''))),('Source',values.get('source',merge.get('source','')))]
    elif source=='change_id':pairs=[('ID',values.get('id',draft.get('id_text',''))),('New ID',values.get('new_id',draft.get('new_id','')))]
    elif source in ('interpolate','swap'):
        slots=('a','b') if source=='interpolate' else ('begin','end')
        field='id' if source=='interpolate' else 'ids'
        group=draft.get('anchors' if source=='interpolate' else 'swap',{})
        pairs=[(slot.title()+' ID',values.get(slot+'.'+field,group.get(slot,{}).get(field,''))) for slot in slots]
    else:pairs=[('Notes' if source=='notes' else 'ID',values.get('notes' if source=='notes' else 'track_id' if source=='tracking' else 'id',draft.get('id_text','')))]
    return [dict(name=name,text=str(text)) for name,text in pairs]


class OperationStash:
    def __init__(self, directory=None, *, automatic_limit=1000):
        self.videos = {};self.serials={}
        self.directory=Path(directory) if directory is not None else None
        self.automatic_limit=automatic_limit
        self._executor=None;self._pending={};self.last_error=''

    @staticmethod
    def now():
        return datetime.now(timezone.utc).isoformat(timespec='milliseconds')

    def path(self,video):
        return self.directory/(hashlib.sha256(self.video_key(video).encode('utf-8')).hexdigest()[:24]+'.json')

    @staticmethod
    def video_key(video):
        return os.path.normcase(str(Path(video).resolve())) if video else ''

    def entries(self, video):
        key=self.video_key(video)
        if key not in self.videos:
            entries=[]
            if key and self.directory is not None and self.path(video).exists():
                try:
                    saved=json.loads(self.path(video).read_text(encoding='utf-8'));entries=saved['entries']
                    self.serials[key]=saved.get('last_serial',0)
                    for entry in entries:
                        entry['picture_refs']={int(frame):ref for frame,ref in entry.get('picture_refs',{}).items()}
                except (OSError,ValueError,KeyError,TypeError) as exc:
                    entries=[];self.last_error=str(exc)
            self.videos[key]=entries
            self.serials[key]=max(self.serials.get(key,0),max((row.get('serial',0) for row in entries),default=0))
        return self.videos[key]

    def save(self,video):
        if self.directory is None or not video:return
        if self._executor is None:self._executor=ThreadPoolExecutor(max_workers=1,thread_name_prefix='operation-stash')
        key=self.video_key(video);previous=self._pending.get(key)
        if previous is not None:previous.cancel()
        data=dict(video=key,entries=copy.deepcopy(self.entries(video)),last_serial=self.serials.get(key,0))
        path=self.path(video)
        def write():
            temporary=path.with_suffix('.'+uuid4().hex+'.tmp')
            try:
                path.parent.mkdir(parents=True,exist_ok=True)
                temporary.write_text(json.dumps(data,ensure_ascii=False,separators=(',',':')),encoding='utf-8')
                os.replace(temporary,path);self.last_error=''
            except (OSError,ValueError,TypeError) as exc:self.last_error=str(exc)
            finally:
                try:temporary.unlink(missing_ok=True)
                except OSError:pass
        self._pending[key]=self._executor.submit(write)

    def close(self):
        if self._executor is not None:self._executor.shutdown(wait=True);self._executor=None

    def touch(self,video,entry):
        entry['updated_at']=self.now();self.save(video)

    def add(self, video, draft, timeline=None):
        if not video:
            raise ValueError('Open a video before storing an operation.')
        entry = copy.deepcopy(draft)
        entry['key'] = uuid4().hex
        entry.setdefault('created_at',self.now());entry['updated_at']=entry['created_at']
        entry.setdefault('record_type','manual');entry.setdefault('source','range')
        entry['parts']=operation_parts(entry)
        entry['id_text']=' | '.join(part['text'] for part in entry['parts'])
        self.entries(video)
        key=self.video_key(video);self.serials[key]+=1;entry['serial']=self.serials[key]
        if entry.get('auto_name'):
            label=entry.get('source_label',entry['source']).removeprefix('Edit / ')
            entry['name']=f"{label} #{entry['serial']:04d}"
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
        inputs=entry.get('input_values',{})
        for key in ('a.frame','b.frame','begin.frame','end.frame','start','end'):
            text=str(inputs.get(key,''))
            if text.isdecimal() and int(text)>0:frames.add(int(text))
        for anchor in inputs.get('mid_anchors',[]):
            text=str(anchor.get('frame',''))
            if text.isdecimal() and int(text)>0:frames.add(int(text))
        entry['picture_refs'] = {frame:timeline.reference(frame) for frame in frames} if timeline else {}
        self.entries(video).append(entry)
        automatic=[row for row in self.entries(video) if row.get('record_type')=='automatic']
        if len(automatic)>self.automatic_limit:
            expired={row['key'] for row in automatic[:-self.automatic_limit]}
            self.entries(video)[:]=[row for row in self.entries(video) if row['key'] not in expired]
        self.save(video)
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
        if auto_name and 'serial' not in entry:
            entry['name'] = (entry.get('id_text','').strip() or 'Range')+' · '+entry['range_text']

    def remove(self, video, key):
        entries = self.entries(video)
        entries[:] = [entry for entry in entries if entry['key'] != key]
        self.save(video)

    def append(self, entry, draft, *, timeline=None):
        if entry.get('invalid'):
            raise ValueError(entry['invalid'])
        merged = copy.deepcopy(entry)
        ranges = []
        for a,b in sorted([*entry.get('ranges',[]), *draft.get('ranges',[])]):
            if ranges and a <= ranges[-1][1]+1:
                ranges[-1] = (ranges[-1][0],max(ranges[-1][1],b))
            else:
                ranges.append((a,b))
        ids = sorted(set(entry.get('auto_ids',[])) | set(draft.get('auto_ids',[])))
        names = sorted(set(entry.get('manual_names',[])) | set(draft.get('manual_names',[])))
        merged.update(ranges=ranges,range_text=ranges_to_text(ranges),auto_ids=ids,manual_names=names,
                      id_text=', '.join([*map(str,ids),*names]),last_frame=draft['last_frame'],
                      all_ids=entry.get('all_ids',False) or draft.get('all_ids',False),
                      all_frames=entry.get('all_frames',False) or draft.get('all_frames',False))
        left,right=operation_parts(entry),operation_parts(draft)
        if len(left)>1 or len(right)>1:
            parts=[]
            for index in range(max(len(left),len(right))):
                a=left[index] if index<len(left) else dict(name=right[index]['name'],text='')
                b=right[index] if index<len(right) else dict(text='')
                tokens=dict.fromkeys(token.strip() for text in (a['text'],b['text']) for token in text.replace(';',',').split(',') if token.strip())
                parts.append(dict(name=a['name'],text=', '.join(tokens)))
            merged['parts']=parts;merged['id_text']=' | '.join(part['text'] for part in parts)
        else:merged['parts']=[dict(name=left[0]['name'],text=merged['id_text'])]
        for group,slots in (('anchors',('a','b')),('swap',('begin','end'))):
            candidates = [copy.deepcopy(fields) for value in (entry,draft) for fields in value.get(group,{}).values()
                          if str(fields.get('frame','')).strip().isdigit()]
            if candidates:
                candidates.sort(key=lambda fields:int(fields['frame']))
                merged[group] = dict(zip(slots,(candidates[0],candidates[-1])))
            else:
                merged[group] = copy.deepcopy(entry.get(group) or draft.get(group) or {})
        if entry.get('merge') or draft.get('merge'):
            target = (entry.get('merge') or draft['merge']).get('target','')
            merged['merge'] = dict(target=target,source=', '.join(str(tid) for tid in ids if str(tid) != target.strip()))
            if len(merged['parts'])==2:merged['merge']=dict(target=merged['parts'][0]['text'],source=merged['parts'][1]['text'])
        for field in ('new_id','class','box'):
            if draft.get(field) and not merged.get(field):
                merged[field] = copy.deepcopy(draft[field])
        frames = {merged['last_frame']}
        if not merged['all_frames']:
            frames.update(point for interval in ranges for point in interval)
        frames.update(int(fields['frame']) for group in ('anchors','swap') for fields in merged.get(group,{}).values()
                      if str(fields.get('frame','')).strip().isdigit())
        refs = {**entry.get('picture_refs',{}), **draft.get('picture_refs',{})}
        merged['picture_refs'] = {frame:refs[frame] if frame in refs else timeline.reference(frame) for frame in frames} if timeline else refs
        if merged.get('auto_name',True) and 'serial' not in merged:
            merged['name'] = (merged['id_text'] or 'Range')+' · '+merged['range_text']
        entry.clear()
        entry.update(merged)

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
                            changes.append((values,'frame',resolved.get(old,old)))
                inputs=entry.get('input_values',{})
                for values,key in [*((inputs,key) for key in ('a.frame','b.frame','begin.frame','end.frame','start','end')),
                                   *((anchor,'frame') for anchor in inputs.get('mid_anchors',[]))]:
                    text=str(values.get(key,''))
                    if text.isdecimal() and int(text)>0:changes.append((values,key,resolved.get(int(text),int(text))))
                old_text=entry.get('range_text','')
                entry['ranges'] = intervals
                entry['range_text'] = ranges_to_text(intervals)
                if inputs.get('range')==old_text:inputs['range']=entry['range_text']
                if entry.get('last_frame') is not None:
                    entry['last_frame'] = resolved.get(entry['last_frame'],entry['last_frame'])
                if entry.get('auto_name') and 'serial' not in entry:
                    entry['name'] = (entry.get('id_text','').strip() or 'Range')+' · '+entry['range_text']
                for values,key,frame in changes:
                    values[key] = str(frame)
                entry['picture_refs'] = {}
                entry.pop('invalid',None)
            except UnresolvedPicture:
                entry['invalid'] = 'Endpoint picture identity is unavailable; store the draft again.'
        self.save(video)
