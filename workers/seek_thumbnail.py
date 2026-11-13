"""Interruptible approximate previews with one latest request and bounded image cache."""
from collections import OrderedDict
from threading import Condition, Thread
import re

import cv2
import numpy as np
from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QImage
import subprocess
from media.video_frame_reader import _hidden_subprocess_kwargs
from media.video_pts_index import mpegts_timestamp_filter
from media.decoding import video_color_metadata, resolve_ffprobe_executable
from media.color import ffmpeg_color_filter


class SeekThumbnailWorker(QObject):
    completed=Signal(object)
    cache_ready=Signal(object)
    BASE_COUNT=256
    CACHE_BYTES=72*1024*1024
    CACHE_COUNT=768
    LOCAL_COUNT=64

    def __init__(self,parent=None):
        super().__init__(parent)
        self.condition=Condition()
        self.pending=None
        self.serial=0
        self.closed=False
        self.thread=None
        self.cache=OrderedDict()
        self.cache_bytes=0
        self.cache_epoch=0
        self.local_cache=OrderedDict()
        self.exact_cache=set()
        self.base_cache=OrderedDict()
        self.base_pending=OrderedDict()
        self.base_scope=None
        self.background_allowed=False
        self.current_base=False
        self.document=None
        self.process=None

    def _interrupt(self):
        if self.process is not None and self.process.poll() is None:
            try:
                self.process.kill()
            except OSError:
                pass  # The decoder may have exited between poll and kill.

    def cached(self,request, *, include_base=True):
        with self.condition:
            if self.document!=request['document']:
                return None
            key=self.cache_key(request)
            cache=self.local_cache if request.get('local') else self.cache
            image=cache.get(key)
            needs_exact = request.get('expected_pts') is not None or request.get('exact_ordinal') is not None
            if request.get('accurate') and needs_exact and key not in self.exact_cache:
                image=None
            if image is not None:
                cache.move_to_end(key)
            elif include_base and not request.get('local'):
                image=self.base_cache.get(key)
            return image

    @staticmethod
    def view_key(request):
        return (request['width'],request.get('height'),bool(request.get('local')),
                request.get('crop'),request.get('quad'))

    @classmethod
    def cache_key(cls,request):
        key=(request['epoch'],request['frame'],request['width'])
        return key+(request.get('height'),request['crop'],request['quad']) if request.get('local') else key

    def is_exact(self,request):
        with self.condition:
            cache=self.local_cache if request.get('local') else self.cache
            key=self.cache_key(request)
            return self.document==request['document'] and key in cache and key in self.exact_cache

    def clear_fine_cache(self):
        self.cache.clear();self.local_cache.clear();self.exact_cache.clear();self.cache_bytes=0

    @staticmethod
    def decode_size(request):
        if request.get('local'):
            width,height=request['crop'][2:]
            scale=min(240/max(1,width),135/max(1,height))
            return max(1,round(width*scale)),max(1,round(height*scale))
        return request['width'],request['height']

    @staticmethod
    def local_image(rgb,request):
        if not request.get('local'):
            return rgb
        left,top,width,height=request['crop']
        points=np.asarray(request['quad'],np.float32).reshape(4,2)-[left,top]
        points*=np.asarray([rgb.shape[1]/width,rgb.shape[0]/height])
        target=np.asarray([(0,0),(request['width'],0),(request['width'],request['height']),(0,request['height'])],np.float32)
        matrix=cv2.getPerspectiveTransform(points.astype(np.float32),target)
        return cv2.warpPerspective(rgb,matrix,(request['width'],request['height']),flags=cv2.INTER_LINEAR)

    def _start(self):
        if self.thread is None:
            self.thread=Thread(target=self.run,daemon=True,name='seek-thumbnail')
            self.thread.start()

    def set_baseline(self,requests):
        """Keep the small baseline separate from the disposable fine-image LRU."""
        if not requests:
            return
        first=requests[0]
        scope=(first['document'],first['epoch'],first['width'],first['height'])
        with self.condition:
            if self.closed or self.base_scope==scope:
                return
            self.serial+=1
            self._interrupt()
            self.pending=None
            if self.document!=first['document']:
                self.clear_fine_cache()
            self.document=first['document']
            self.base_scope=scope
            self.base_cache.clear()
            self.base_pending=OrderedDict(((r['epoch'],r['frame'],r['width']),dict(r,base=True,prefetch=True))
                                          for r in requests[:self.BASE_COUNT])
            self._start()
            self.condition.notify()

    def allow_background(self,allowed):
        with self.condition:
            self.background_allowed=bool(allowed)
            if not allowed and self.current_base:
                self.serial+=1
                self._interrupt()
            self.condition.notify()

    def decode(self,request,serial):
        ordinal = request.get('exact_ordinal') if request.get('accurate') else None
        if ordinal is None or request.get('expected_pts') is None:
            return self.decode_image(request, serial, ordinal=ordinal)
        try:
            image = self.decode_image(request, serial)
        except ValueError:
            image = None
        if image is not None and request.get('exact'):
            return image
        try:
            # An indexed seek can still overshoot on damaged or unusual streams.
            # Counting decoded frames from the start is independent of PTS.
            return self.decode_image(request, serial, ordinal=ordinal)
        except ValueError:
            if image is None:
                raise
            return image

    def decode_image(self, request, serial, *, ordinal=None):
        verify = ordinal is None and request.get('accurate') and request.get('expected_pts') is not None
        # ffprobe rounds timestamps to microseconds. Include that rounding
        # margin when selecting the frame, as well as when verifying it.
        pts_tolerance = 2e-6
        if request.get('local') and not all(request['crop'][2:]):
            image=QImage(request['width'],request['height'],QImage.Format.Format_RGB888)
            image.fill(0);return image
        command=[request['ffmpeg'] or 'ffmpeg','-hide_banner','-loglevel','info' if verify else 'error','-threads','1']
        if verify:
            command += ['-copyts']
            seek_pts = request.get('seek_pts')
            if seek_pts is not None:
                command += ['-seek_timestamp', '1', '-ss', f'{seek_pts:.9f}', '-noaccurate_seek']
        elif ordinal is None:
            command += ['-ss', f"{max(0., request['seconds']):.9f}"]
            if not request.get('accurate'):
                command += ['-noaccurate_seek']
        filters=[]
        if verify:
            if request.get('seek_pts') is not None:
                unwrap = mpegts_timestamp_filter(request['path'], request['expected_pts'])
                if unwrap:
                    filters.append(unwrap)
            cutoff = request['expected_pts'] - pts_tolerance
            filters.append(f"select=gte(t\\,{cutoff:.12f})")
        elif ordinal is not None:
            filters.append(f"select=eq(n\\,{ordinal-1})")
        if request.get('local'):
            x,y,cw,ch=request['crop'];filters.append(f'crop={cw}:{ch}:{x}:{y}:exact=1')
        width,height=self.decode_size(request)
        color = ffmpeg_color_filter(video_color_metadata(request['path'], resolve_ffprobe_executable('', request['ffmpeg'] or 'ffmpeg')))
        filters.append(f'scale={width}:{height}')
        if color:
            filters.append(color)
        if verify:filters.append('showinfo=checksum=0')
        command+=['-i',request['path'],
            '-map','0:v:0','-an','-sn','-dn','-frames:v','1','-vf',','.join(filters),'-fps_mode','passthrough',
            '-threads','1','-pix_fmt','rgb24','-f','rawvideo','-vcodec','rawvideo','pipe:1']
        with self.condition:
            if self.closed or serial!=self.serial:
                raise InterruptedError()
            process=self.process=subprocess.Popen(command,stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,stderr=subprocess.PIPE,**_hidden_subprocess_kwargs())
        try:
            try:
                data,error=process.communicate(timeout=30 if ordinal is not None else 10)
            except subprocess.TimeoutExpired:
                process.kill();process.communicate()
                raise ValueError('Preview decoder timed out')
            if self.closed:
                raise InterruptedError()
            if process.returncode or len(data)!=width*height*3:
                raise ValueError(error.decode('utf-8',errors='replace')[-300:] or 'Preview unavailable')
            if verify:
                log=error.decode('utf-8',errors='replace')
                base=re.search(r'config in time_base:\s*(\d+)/(\d+)',log)
                stamp=re.search(r'\bn:\s*0\s+pts:\s*(-?\d+)\s+pts_time:',log)
                decoded_pts = int(stamp[1])*int(base[1])/int(base[2]) if base and stamp else None
                request['exact'] = decoded_pts is not None and abs(decoded_pts - request['expected_pts']) <= pts_tolerance
            elif ordinal is not None:
                request['exact'] = True
            rgb=np.frombuffer(data,np.uint8).reshape(height,width,3)
            rgb=np.ascontiguousarray(self.local_image(rgb,request))
            return QImage(rgb.data,rgb.shape[1],rgb.shape[0],rgb.strides[0],QImage.Format.Format_RGB888).copy()
        finally:
            with self.condition:
                if self.process is process:
                    self.process=None

    def nearest_cached(self,request,radius=None, *, baseline_only=False):
        with self.condition:
            if self.document!=request['document']:
                return None
            if request.get('local'):
                key=self.cache_key(request)
                candidates=[(abs(k[1]-request['frame']),0,k[1],image) for k,image in self.local_cache.items()
                            if k[0]==key[0] and k[2:]==key[2:] and (radius is None or abs(k[1]-request['frame'])<=radius)]
            else:
                candidates=[(abs(frame-request['frame']),rank,frame,image)
                        for rank,cache in enumerate((self.base_cache,) if baseline_only else (self.cache,self.base_cache))
                        for (epoch,frame,width),image in cache.items()
                        if epoch==request['epoch'] and width==request['width']
                        and (radius is None or abs(frame-request['frame'])<=radius)]
            if candidates:
                _,_,frame,image=min(candidates,key=lambda entry:entry[:3])
                return frame,image

    def submit(self,request):
        with self.condition:
            if self.closed:
                return
            self.serial+=1
            self._interrupt()
            self.pending=request
            self._start()
            self.condition.notify()

    def cancel(self, *, clear=False):
        with self.condition:
            if clear or not self.current_base:
                self.serial+=1
                self._interrupt()
            self.pending=None
            if clear:
                self.cache_epoch+=1
                self.clear_fine_cache();self.document=None
                self.base_cache.clear();self.base_pending.clear();self.base_scope=None
            self.condition.notify()

    def close(self):
        with self.condition:
            self.closed=True
            self.serial+=1
            self._interrupt()
            self.pending=None
            self.condition.notify()

    def run(self):
        try:
            while True:
                with self.condition:
                    self.condition.wait_for(lambda:self.closed or self.pending is not None
                                            or (self.background_allowed and bool(self.base_pending)))
                    if self.closed:
                        return
                    if self.pending is not None:
                        request,self.pending=self.pending,None
                    else:
                        request=next(iter(self.base_pending.values()))
                    self.current_base=bool(request.get('base'))
                    serial=self.serial
                    cache_epoch=self.cache_epoch
                    if self.document != request['document']:
                        self.clear_fine_cache()
                        self.base_cache.clear();self.base_pending.clear();self.base_scope=None
                        self.document=request['document']
                result={key:value for key,value in request.items() if key not in ('cached_image','neighbors')}
                try:
                    key=self.cache_key(request)
                    thumbnail=self.cached(request,include_base=not request.get('accurate'))
                    exact=self.is_exact(request)
                    if thumbnail is None:
                        image=request.get('cached_image')
                        if request.get('local') and not all(request['crop'][2:]):
                            image=None
                        if image is None:
                            thumbnail=self.decode(request,serial)
                            exact=bool(request.get('exact'))
                        else:
                            if request.get('local'):
                                x,y,cw,ch=request['crop'];image=image[y:y+ch,x:x+cw]
                            width,height=self.decode_size(request)
                            rgb=cv2.cvtColor(cv2.resize(image,(width,height),interpolation=cv2.INTER_AREA),cv2.COLOR_BGR2RGB)
                            rgb=self.local_image(rgb,request)
                            thumbnail=QImage(rgb.data,rgb.shape[1],rgb.shape[0],rgb.strides[0],QImage.Format.Format_RGB888).copy()
                            exact=bool(request.get('cached_exact'))
                        with self.condition:
                            if not self.closed and cache_epoch==self.cache_epoch and self.document==request['document'] and not request.get('base'):
                                cache=self.local_cache if request.get('local') else self.cache
                                old=cache.pop(key,None)
                                if old is not None:self.cache_bytes-=old.sizeInBytes()
                                cache[key]=thumbnail
                                if exact:self.exact_cache.add(key)
                                else:self.exact_cache.discard(key)
                                self.cache_bytes+=thumbnail.sizeInBytes()
                                while (self.cache_bytes>self.CACHE_BYTES or len(self.cache)+len(self.local_cache)>self.CACHE_COUNT
                                       or len(self.local_cache)>self.LOCAL_COUNT):
                                    pool=self.local_cache if self.local_cache else self.cache
                                    old_key,old=pool.popitem(last=False)
                                    self.exact_cache.discard(old_key)
                                    self.cache_bytes-=old.sizeInBytes()
                        image=None
                    with self.condition:
                        scope=(request['document'],request['epoch'],request['width'],request.get('height'))
                        if request.get('base') and not self.closed and cache_epoch==self.cache_epoch and self.base_scope==scope and key in self.base_pending:
                            self.base_cache[key]=thumbnail
                            self.base_pending.pop(key,None)
                    self.cache_ready.emit(request['document'])
                    result.pop('cached_image',None)
                    result['image']=thumbnail
                    result['exact']=exact
                except InterruptedError:
                    with self.condition:
                        self.current_base=False
                    continue
                except Exception as exc:
                    result['error']=str(exc)
                with self.condition:
                    if request.get('base') and result.get('error') and serial==self.serial:
                        self.base_pending.pop(key,None)
                    if not self.closed and serial==self.serial and not request.get('prefetch'):
                        self.completed.emit(result)
                    self.current_base=False
                request=None
        finally:
            with self.condition:
                self.clear_fine_cache()
                self.base_cache.clear();self.base_pending.clear()
