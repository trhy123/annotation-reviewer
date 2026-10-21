"""Interruptible approximate previews with one latest request and bounded image cache."""
from collections import OrderedDict
from threading import Condition, Thread

import cv2
from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QImage
import subprocess
from media.video_frame_reader import _hidden_subprocess_kwargs


class SeekThumbnailWorker(QObject):
    completed=Signal(object)
    cache_ready=Signal(object)
    BASE_COUNT=256
    CACHE_BYTES=72*1024*1024
    CACHE_COUNT=768

    def __init__(self,parent=None):
        super().__init__(parent)
        self.condition=Condition()
        self.pending=None
        self.serial=0
        self.closed=False
        self.thread=None
        self.cache=OrderedDict()
        self.cache_bytes=0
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
            key=(request['epoch'],request['frame'],request['width'])
            image=self.cache.get(key)
            if image is not None:
                self.cache.move_to_end(key)
            elif include_base:
                image=self.base_cache.get(key)
            return image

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
                self.cache.clear();self.cache_bytes=0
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
        command=[request['ffmpeg'] or 'ffmpeg','-hide_banner','-loglevel','error','-threads','1',
            '-ss',f"{request['seconds']:.6f}"]
        if not request.get('accurate'):
            command+=['-noaccurate_seek']
        command+=['-i',request['path'],
            '-map','0:v:0','-an','-sn','-dn','-frames:v','1','-vf',f"scale={request['width']}:{request['height']}",
            '-threads','1','-pix_fmt','rgb24','-f','rawvideo','-vcodec','rawvideo','pipe:1']
        with self.condition:
            if self.closed or serial!=self.serial:
                raise InterruptedError()
            process=self.process=subprocess.Popen(command,stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,stderr=subprocess.PIPE,**_hidden_subprocess_kwargs())
        try:
            try:
                data,error=process.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill();process.communicate()
                raise ValueError('Preview decoder timed out')
            if self.closed:
                raise InterruptedError()
            width,height=request['width'],request['height']
            if process.returncode or len(data)!=width*height*3:
                raise ValueError(error.decode('utf-8',errors='replace')[-300:] or 'Preview unavailable')
            return QImage(data,width,height,width*3,QImage.Format.Format_RGB888).copy()
        finally:
            with self.condition:
                if self.process is process:
                    self.process=None

    def nearest_cached(self,request,radius=None):
        with self.condition:
            if self.document!=request['document']:
                return None
            candidates=[(abs(frame-request['frame']),rank,frame,image)
                        for rank,cache in enumerate((self.cache,self.base_cache))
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
                self.cache.clear();self.cache_bytes=0;self.document=None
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
                    if self.document != request['document']:
                        self.cache.clear();self.cache_bytes=0
                        self.base_cache.clear();self.base_pending.clear();self.base_scope=None
                        self.document=request['document']
                result={key:value for key,value in request.items() if key not in ('cached_image','neighbors')}
                try:
                    key=(request['epoch'],request['frame'],request['width'])
                    thumbnail=self.cached(request,include_base=not request.get('accurate'))
                    if thumbnail is None:
                        image=request.get('cached_image')
                        if image is None:
                            thumbnail=self.decode(request,serial)
                        else:
                            height=max(1,round(image.shape[0]*request['width']/image.shape[1]))
                            rgb=cv2.cvtColor(cv2.resize(image,(request['width'],height),interpolation=cv2.INTER_AREA),cv2.COLOR_BGR2RGB)
                            thumbnail=QImage(rgb.data,rgb.shape[1],rgb.shape[0],rgb.strides[0],QImage.Format.Format_RGB888).copy()
                        with self.condition:
                            if not self.closed and self.document==request['document'] and not request.get('base'):
                                old=self.cache.pop(key,None)
                                if old is not None:self.cache_bytes-=old.sizeInBytes()
                                self.cache[key]=thumbnail
                                self.cache_bytes+=thumbnail.sizeInBytes()
                                while self.cache_bytes>self.CACHE_BYTES or len(self.cache)>self.CACHE_COUNT:
                                    _,old=self.cache.popitem(last=False)
                                    self.cache_bytes-=old.sizeInBytes()
                        image=None
                    with self.condition:
                        scope=(request['document'],request['epoch'],request['width'],request.get('height'))
                        if request.get('base') and not self.closed and self.base_scope==scope and key in self.base_pending:
                            self.base_cache[key]=thumbnail
                            self.base_pending.pop(key,None)
                    self.cache_ready.emit(request['document'])
                    result.pop('cached_image',None)
                    result['image']=thumbnail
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
                self.cache.clear();self.cache_bytes=0
                self.base_cache.clear();self.base_pending.clear()
