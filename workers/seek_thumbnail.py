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
    CACHE_BYTES=64*1024*1024
    CACHE_COUNT=512

    def __init__(self,parent=None):
        super().__init__(parent)
        self.condition=Condition()
        self.pending=None
        self.serial=0
        self.closed=False
        self.thread=None
        self.cache=OrderedDict()
        self.cache_bytes=0
        self.document=None
        self.process=None

    def _interrupt(self):
        if self.process is not None and self.process.poll() is None:
            try:
                self.process.kill()
            except OSError:
                pass  # The decoder may have exited between poll and kill.

    def cached(self,request):
        with self.condition:
            if self.document!=request['document']:
                return None
            key=(request['epoch'],request['frame'],request['width'])
            image=self.cache.get(key)
            if image is not None:
                self.cache.move_to_end(key)
            return image

    def decode(self,request,serial):
        command=[request['ffmpeg'] or 'ffmpeg','-hide_banner','-loglevel','error','-threads','1',
            '-ss',f"{request['seconds']:.6f}",'-noaccurate_seek','-i',request['path'],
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

    def nearest_cached(self,request,radius):
        with self.condition:
            if self.document!=request['document']:
                return None
            candidates=[(abs(frame-request['frame']),frame,image) for (epoch,frame,width),image in self.cache.items()
                        if epoch==request['epoch'] and width==request['width'] and abs(frame-request['frame'])<=radius]
            if candidates:
                _,frame,image=min(candidates,key=lambda entry:entry[:2])
                return frame,image

    def submit(self,request):
        with self.condition:
            if self.closed:
                return
            self.serial+=1
            self._interrupt()
            self.pending=request
            if self.thread is None:
                self.thread=Thread(target=self.run,daemon=True,name='seek-thumbnail')
                self.thread.start()
            self.condition.notify()

    def cancel(self, *, clear=False):
        with self.condition:
            self.serial+=1
            self.pending=None
            self._interrupt()
            if clear:
                self.cache.clear();self.cache_bytes=0;self.document=None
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
                    self.condition.wait_for(lambda:self.closed or self.pending is not None)
                    if self.closed:
                        return
                    request,self.pending=self.pending,None
                    serial=self.serial
                    if self.document != request['document']:
                        self.cache.clear();self.cache_bytes=0
                        self.document=request['document']
                result={key:value for key,value in request.items() if key not in ('cached_image','neighbors')}
                try:
                    key=(request['epoch'],request['frame'],request['width'])
                    thumbnail=self.cached(request)
                    if thumbnail is None:
                        image=request.get('cached_image')
                        if image is None:
                            thumbnail=self.decode(request,serial)
                        else:
                            height=max(1,round(image.shape[0]*request['width']/image.shape[1]))
                            rgb=cv2.cvtColor(cv2.resize(image,(request['width'],height),interpolation=cv2.INTER_AREA),cv2.COLOR_BGR2RGB)
                            thumbnail=QImage(rgb.data,rgb.shape[1],rgb.shape[0],rgb.strides[0],QImage.Format.Format_RGB888).copy()
                        with self.condition:
                            if self.closed or self.document!=request['document']:
                                continue
                            self.cache[key]=thumbnail
                            self.cache_bytes+=thumbnail.sizeInBytes()
                            while self.cache_bytes>self.CACHE_BYTES or len(self.cache)>self.CACHE_COUNT:
                                _,old=self.cache.popitem(last=False)
                                self.cache_bytes-=old.sizeInBytes()
                        self.cache_ready.emit(request['document'])
                        image=None
                    result.pop('cached_image',None)
                    result['image']=thumbnail
                except InterruptedError:
                    continue
                except Exception as exc:
                    result['error']=str(exc)
                with self.condition:
                    if not self.closed and serial==self.serial and not request.get('prefetch'):
                        self.completed.emit(result)
                    if not self.closed and serial==self.serial and self.pending is None and not result.get('error'):
                        neighbors=list(request.get('neighbors',[]))
                        while neighbors:
                            neighbor=neighbors.pop(0)
                            if self.cached(neighbor) is None:
                                self.pending=dict(neighbor,prefetch=True,neighbors=neighbors)
                                break
        finally:
            self.cache.clear();self.cache_bytes=0
