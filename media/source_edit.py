"""Non-destructive source edits. Public frame ranges are one-based, inclusive."""
from pathlib import Path
import json
import os
from concurrent.futures import CancelledError
import tempfile
import subprocess

import numpy as np

from media.analysis_clock import source_video_fingerprint
from media.export_clock import _probe, probe_source_timing, run_media


def _spans(low, high, positive, negative):
    """Union minus exclusions, using half-open intervals."""
    breaks = sorted({low,high,*(x for span in positive+negative for x in span)})
    result = []
    for a,b in zip(breaks,breaks[1:]):
        if any(left<=a<right for left,right in positive) and not any(left<=a<right for left,right in negative):
            if result and result[-1][1]==a:
                result[-1] = result[-1][0],b
            else:
                result.append((a,b))
    return result


def time_plan(n, intervals):
    keep,remove = [],[]
    for kind,a,b in intervals:
        if kind not in ('keep','remove') or not 1<=a<=b<=n:
            raise ValueError('Invalid source range.')
        (keep if kind=='keep' else remove).append((a,b+1))
    result = _spans(1,n+1,keep or [(1,n+1)],remove)
    if not result:
        raise ValueError('Cannot remove every frame.')
    return [(a,b-1) for a,b in result]


def area_plan(size, areas):
    """Return the output rectangle, visible tiles and black tiles in source pixels."""
    width,height = size
    keep,exclude = [],[]
    for kind,x,y,w,h in areas:
        if (kind not in ('keep','exclude') or not all(type(v) is int for v in (x,y,w,h))
                or min(x,y)<0 or min(w,h)<1 or x+w>width or y+h>height):
            raise ValueError('Invalid crop or incompatible operation.')
        (keep if kind=='keep' else exclude).append((x,y,x+w,y+h))
    if not keep:
        keep = [(0,0,width,height)]
    left,top = min(r[0] for r in keep),min(r[1] for r in keep)
    right,bottom = max(r[2] for r in keep),max(r[3] for r in keep)
    bounds = (left,top,right-left,bottom-top)
    lines = sorted({top,bottom,*(v for r in keep+exclude for v in (r[1],r[3]) if top<v<bottom)})
    visible,hidden = [],[]
    for a,b in zip(lines,lines[1:]):
        pos,neg = ([(x,u) for x,y,u,v in group if y<=a<v] for group in (keep,exclude))
        cursor = left
        for x,u in _spans(left,right,pos,neg):
            if cursor<x:
                hidden.append((cursor,a,x-cursor,b-a))
            visible.append((x,a,u-x,b-a))
            cursor = u
        if cursor<right:
            hidden.append((cursor,a,right-cursor,b-a))
    if not visible:
        raise ValueError('No visible area remains.')
    # Exclusions that shave off whole edges can leave an ordinary rectangle.
    x,y = min(r[0] for r in visible),min(r[1] for r in visible)
    w,h = max(r[0]+r[2] for r in visible)-x,max(r[1]+r[3] for r in visible)-y
    if sum(r[2]*r[3] for r in visible)==w*h:
        bounds = (x,y,w,h)
        visible,hidden = [bounds],[]
    return (None if bounds==(0,0,width,height) else bounds),visible,hidden


def _check_cancel(cancel):
    if cancel and cancel():
        raise CancelledError()


def match_picture(source, frame, candidate, first, last, *, cancel=None, progress=None):
    """Suggest a same-view correspondence. Never authorise label transfer here."""
    import cv2
    def features(image):
        gray = cv2.cvtColor(cv2.resize(image,(128,96),interpolation=cv2.INTER_AREA),cv2.COLOR_BGR2GRAY)
        return cv2.Sobel(gray,cv2.CV_32F,1,0),cv2.Sobel(gray,cv2.CV_32F,0,1)
    if not 1<=first<=last or frame<1:
        raise ValueError('Invalid search range.')
    ref,scan = (cv2.VideoCapture(str(p)) for p in (source,candidate))
    try:
        ref.set(cv2.CAP_PROP_POS_FRAMES,frame-1)
        ok,image = ref.read()
        if not ok:
            raise ValueError('Cannot read reference picture.')
        target = np.array(features(image))
        scan.set(cv2.CAP_PROP_POS_FRAMES,first-1)
        scores = []
        for i in range(first,last+1):
            _check_cancel(cancel)
            if progress and (i-first) % 8 == 0:
                progress(i-first,last-first+1)
            ok,image = scan.read()
            if not ok:
                raise ValueError('Cannot read search range.')
            scores.append((float(np.mean(np.abs(features(image)-target))),i))
        _check_cancel(cancel)
        if progress:
            progress(last-first+1,last-first+1)
        scores.sort()
        return dict(frame=scores[0][1],error=scores[0][0],
                    margin=scores[1][0]-scores[0][0] if len(scores)>1 else None)
    finally:
        ref.release()
        scan.release()


def _inspect(exe,path,cancel=None):
    base,edges = probe_source_timing(exe,path,cancel)
    video = _probe(exe,path,'v:0','stream=width,height,field_order','-show_streams',cancel=cancel)['streams'][0]
    audio = _probe(exe,path,'a:0','stream=start_time','-show_streams',cancel=cancel).get('streams',[])
    return dict(path=path,edges=[float(base*i) for i in edges],count=len(edges)-1,
                size=[video['width'],video['height']],audio=audio,field_order=video.get('field_order'))


def _render(exe,inputs,parts,dest,copy,crop=None,masked=(),cancel=None):
    cmd = [str(exe),'-nostdin','-v','error','-xerror','-n']
    if copy:
        i,a,b = parts[0]
        src = inputs[i]
        keys = _probe(exe,src['path'],'v:0','frame=key_frame','-show_frames',cancel=cancel)['frames']
        if not keys[a-1]['key_frame'] or (b<len(keys) and not keys[b]['key_frame']):
            raise ValueError('Copy requires a keyframe at the start and after the last frame, or EOF.')
        edges = src['edges']
        cmd += ['-ss',str(edges[a-1]-edges[0]),'-i',str(src['path']),'-t',str(edges[b]-edges[a-1]),
                '-map','0:v:0','-map','0:a:0?','-c','copy','-frames:v',str(b-a+1)]
    else:
        orders = {inputs[i]['field_order'] for i,_,_ in parts}
        interlace = orders & {'tt','bb','tb','bt'}
        if interlace and (len(orders)!=1 or (crop and (crop[1]%2 or crop[3]%2))):
            raise ValueError('Use matching field orders and an even vertical crop for interlaced video.')
        for src in inputs:
            cmd += ['-i',str(src['path'])]
        sound = any(inputs[i]['audio'] for i,_,_ in parts)
        filters = []
        for j,(i,a,b) in enumerate(parts):
            src = inputs[i]
            edges = src['edges']
            crop_filter = ''
            if crop:
                x,y,w,h = crop
                crop_filter = f',crop={w}:{h}:{x}:{y}:exact=1'
            if masked:
                # drawbox uses studio-range black even for full-range MJPEG input.
                crop_filter += ',scale=out_range=tv,format=yuv444p,setrange=tv'
            for mx,my,mw,mh in masked:
                ox,oy = crop[:2] if crop else (0,0)
                crop_filter += f',drawbox=x={mx-ox}:y={my-oy}:w={mw}:h={mh}:color=black:t=fill'
            filters.append(f'[{i}:v:0]trim=start_frame={a-1}:end_frame={b},setpts=PTS-STARTPTS{crop_filter},setsar=1[v{j}]')
            if sound:
                duration = edges[b]-edges[a-1]
                if src['audio']:
                    offset = edges[a-1]-float(src['audio'][0].get('start_time',edges[0]))
                    audio = f'[{i}:a:0]asetpts=PTS-STARTPTS,atrim=start={max(0.,offset)},asetpts=PTS-STARTPTS'
                    audio += f',aresample=48000,adelay={round(max(0.,-offset)*48000)}S:all=1,apad'
                else:
                    audio = 'anullsrc=r=48000:cl=stereo'
                filters.append(f'{audio},atrim=duration={duration},aformat=channel_layouts=stereo[a{j}]')
        for typ in ('v','a') if sound else ('v',):
            labels = ''.join(f'[{typ}{j}]' for j in range(len(parts)))
            join = labels+f'concat=n={len(parts)}:v={int(typ=="v")}:a={int(typ=="a")}'
            if typ=='v' and len(parts)>1:
                # concat estimates the terminal picture duration, even zero for a one-frame part.
                count,elapsed = 0,0.
                expr = 'PREV_OUTPTS+PTS-PREV_INPTS'
                for i,a,b in parts:
                    expr = f'if(eq(N,{count}),{round(elapsed*1e6)},{expr})'
                    count += b-a+1
                    edges = inputs[i]['edges']
                    elapsed += edges[b]-edges[a-1]
                join += f",settb=1/1000000,setpts='{expr}'"
            filters.append(join+f'[{typ}]')
        cmd += ['-filter_complex',';'.join(filters),'-map','[v]','-fps_mode','vfr','-enc_time_base','1:1000000',
                '-c:v','libx264','-crf','17','-preset','fast']
        if interlace:
            top = next(iter(interlace)) in ('tt','bt')
            cmd += ['-flags','+ilme+ildct','-x264-params','tff=1' if top else 'bff=1']
        if crop and (crop[2]%2 or crop[3]%2):
            cmd += ['-pix_fmt','yuv444p']
        if sound:
            cmd += ['-map','[a]','-c:a','aac','-b:a','192k']
    result = run_media([*cmd,str(dest)],capture_output=True,cancel=cancel,
                            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if result.returncode:
        raise ValueError(result.stderr.decode('utf8','replace')[-1200:])
    info = _inspect(exe,dest,cancel)
    if not copy and interlace and info['field_order']!=('tt' if top else 'bb'):
        raise ValueError('Could not preserve video field order.')
    return info


def align_annotations(source, replacement, annotation, output, offset, *, ffmpeg='ffmpeg', cancel=None):
    """Write only the target SQLite. Frame numbers are one-based, target = source + offset."""
    from core.source_edit import migrate_project
    source, target = (Path(p).resolve(strict=True) for p in (source,replacement))
    dest = Path(output).resolve()
    if dest.suffix.lower() != '.sqlite' or dest.exists():
        raise ValueError('Choose a new SQLite file.')
    src, dst = (_inspect(ffmpeg,p,cancel) for p in (source,target))
    if src['size'] != dst['size']:
        raise ValueError('Replacement needs a valid range and matching dimensions.')
    if not 1-src['count'] <= offset < dst['count']:
        raise ValueError('No aligned frames in the selected ranges.')
    def edges(item):
        values = item['edges']
        return [round(1e6*(t-values[0])) for t in values]
    old = [f-offset if 1 <= f-offset <= src['count'] else None for f in range(1,dst['count']+1)]
    edit = dict(operation='align',offset=offset,old_frames=old,size=dst['size'],warnings=[],
                sources=[dict(path=str(source),fingerprint=source_video_fingerprint(source))],
                fingerprint=source_video_fingerprint(target),source_edges_us=edges(src),
                playback_edges_us=edges(dst))
    _check_cancel(cancel)
    with tempfile.TemporaryDirectory(dir=dest.parent) as folder:
        path = Path(folder)/dest.name
        migrate_project(annotation,path,target,edit,cancel=cancel)
        _check_cancel(cancel)
        if os.name=='nt':
            path.rename(dest)
        else:
            os.link(path,dest)
    return edit


def edit_source(source, output, first, last, *, operation='keep', replacement=None,
                replacement_range=None, confirmed_first=None, annotation=None,
                copy=False, ffmpeg='ffmpeg', crop=None, intervals=None, areas=None, cancel=None):
    """Create a new video and mapping, optionally a new reviewed SQLite project.

    confirmed_first is the old frame corresponding to the first replacement
    picture, only for a manually verified one-to-one, same-coordinate match.
    """
    output = Path(output).resolve()
    source = Path(source).resolve(strict=True)
    if operation not in ('keep','remove','replace') or copy and operation!='keep':
        raise ValueError('Copy is only available for one kept interval.')
    if (operation=='replace') != bool(replacement) or (not replacement and confirmed_first is not None):
        raise ValueError('Replacement input mismatch.')
    outputs = [output,Path(str(output)+'.frames.json')]
    if annotation:
        outputs.append(output.with_suffix('.sqlite'))
    if len(set(outputs))!=len(outputs) or any(p.exists() for p in outputs):
        raise FileExistsError('All destinations must be new files.')
    inputs = [_inspect(ffmpeg,source,cancel)]
    n = inputs[0]['count']
    if areas is not None and crop is not None or replacement and (areas or crop or intervals):
        raise ValueError('Invalid crop or incompatible operation.')
    if crop is not None:
        areas = [('keep',*crop)]
    crop,visible,hidden = area_plan(inputs[0]['size'],areas or [])
    if intervals is not None:
        parts = [(0,a,b) for a,b in time_plan(n,intervals)]
        operation = 'trim'
    else:
        if not 1<=first<=last<=n:
            raise ValueError('Invalid source range.')
        parts = [(0,first,last)] if operation=='keep' else [(0,1,first-1)]
    if copy and (crop or hidden or len(parts)!=1):
        raise ValueError('Copy is only available for one kept interval.')
    if replacement:
        inputs.append(_inspect(ffmpeg,Path(replacement).resolve(strict=True),cancel))
        a,b = replacement_range or (1,inputs[1]['count'])
        if not 1<=a<=b<=inputs[1]['count'] or inputs[0]['size']!=inputs[1]['size']:
            raise ValueError('Replacement needs a valid range and matching dimensions.')
        parts.append((1,a,b))
    if operation in ('remove','replace'):
        parts.append((0,last+1,n))
    parts = [(i,a,b) for i,a,b in parts if a<=b]
    if not parts:
        raise ValueError('Cannot remove every frame.')
    old_frames,expected = [],[]
    for i,a,b in parts:
        edges = inputs[i]['edges']
        expected.extend(np.diff(edges[a-1:b+1]).tolist())
        for f in range(a,b+1):
            old = f if not i else None
            if i and confirmed_first is not None and first<=confirmed_first+f-a<=last:
                old = confirmed_first+f-a
            old_frames.append(old)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        files = [Path(tmp)/p.name for p in outputs]
        result = _render(ffmpeg,inputs,parts,files[0],copy,crop,hidden,cancel)
        if result['size']!=(list(crop[2:]) if crop else inputs[0]['size']):
            raise ValueError('Unexpected decoded dimensions. No files published.')
        actual = np.diff(result['edges'])
        if result['count']!=len(old_frames) or not np.allclose(
                actual[:-1],expected[:-1],rtol=0,atol=.002):
            raise ValueError('The output frame count or timestamps disagree with the edit. No files published.')
        def relative(edges):
            return [round(1e6*(t-edges[0])) for t in edges]
        data = dict(version=1,operation=operation,frame_origin=1,parts=parts,
                    sources=[dict(path=str(item['path']),fingerprint=source_video_fingerprint(item['path']))
                             for item in inputs],old_frames=old_frames,
                    playback_edges_us=relative(result['edges']),source_edges_us=relative(inputs[0]['edges']),
                    fingerprint=source_video_fingerprint(files[0]),size=result['size'],warnings=[])
        if intervals is not None:
            data['intervals'] = intervals
        if areas:
            data.update(areas=areas,visible=visible,masked=hidden)
        if crop is not None:
            data['crop'] = list(crop)
            if operation=='keep' and first==1 and last==n:
                data['operation'] = 'crop'
        _check_cancel(cancel)
        if annotation:
            from core.source_edit import migrate_project
            migrate_project(annotation,files[2],output,data,cancel=cancel)
        files[1].write_text(json.dumps(data,ensure_ascii=False),encoding='utf8')
        _check_cancel(cancel)
        published = []
        try:
            for file,dest in zip(files,outputs):
                # Windows rename also refuses existing targets and works on volumes without hard links.
                if os.name=='nt':
                    file.rename(dest)
                else:
                    os.link(file,dest)
                published.append(dest)
        except OSError:
            for dest in published:
                dest.unlink()
            raise
    return data
