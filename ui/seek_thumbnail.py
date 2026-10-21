"""Non-activating timeline thumbnail popup; navigation remains unchanged."""
from pathlib import Path
from bisect import bisect_left
from PySide6.QtCore import QObject, QPoint, Qt, QEvent
from PySide6.QtGui import QGuiApplication, QPixmap
from PySide6.QtWidgets import QFrame, QLabel, QVBoxLayout
from media.video_timeline import get_video_timeline
from media.decoding import resolve_ffmpeg_executable
from ui.help_text import help_message
from workers.seek_thumbnail import SeekThumbnailWorker


class SeekThumbnailController(QObject):
    def __init__(self,window):
        super().__init__(window)
        self.window=window
        self.frame=None
        self.token=0
        self.closed=False
        self.document=None
        self.tools=None
        self.worker=SeekThumbnailWorker(self)
        self.worker.completed.connect(self.accept)
        self.worker.cache_ready.connect(self.refresh_cached_preview)
        window.installEventFilter(self)
        self.popup=QFrame(window,Qt.WindowType.ToolTip | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.popup.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.popup.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.popup.setFrameShape(QFrame.Shape.Box)
        layout=QVBoxLayout(self.popup);layout.setContentsMargins(3,3,3,3);layout.setSpacing(1)
        self.picture=QLabel();self.picture.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.caption=QLabel();self.caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.picture);layout.addWidget(self.caption)

    def hover(self,frame):
        if not self.window.seek_preview_check.isChecked() or not self.window.session.video_path:
            self.hide()
            return
        self.pointer_frame=int(frame)
        maximum=max(1,int(self.window.slider.maximum()))
        stride=max(1,round((maximum-1)/255))
        self.stride=stride
        frame=min(maximum,1+round((int(frame)-1)/stride)*stride)
        book=get_video_timeline(self.window.session.video_path)
        index=self.ready_index(book)
        if index is not None and index.keyframes and frame not in self.window.frame_cache:
            position=bisect_left(index.keyframes,frame)
            candidates=[value for value in index.keyframes[max(0,position-1):position+1] if 1<=value<=maximum]
            if candidates:
                nearest=min(candidates,key=lambda value:abs(value-frame))
                if abs(nearest-frame)<=max(stride,round(self.window.session.fps)):
                    frame=nearest
        if frame==self.frame:
            if self.popup.isVisible():
                self.place()
            return
        self.frame=int(frame)
        self.token+=1
        self.request()

    def eventFilter(self,watched,event):
        if event.type() in (QEvent.Type.Hide,QEvent.Type.WindowDeactivate):
            self.hide()
        return False

    def configure(self):
        self.hide()

    @staticmethod
    def ready_index(book):
        if book is not None and book.future.done() and not book.future.cancelled():
            try:
                return book.future.result()
            except Exception:
                pass
        return None

    def refresh_cached_preview(self,document):
        if self.closed or self.frame is None or document!=self.document:
            return
        path=self.window.session.video_path
        if path is None or document!=(str(Path(path).resolve()),self.window.video_pts_generation):
            return
        request=getattr(self,'current_request',None)
        if request is None or not self.window.seek_preview_check.isChecked():
            return
        nearby=self.worker.nearest_cached(request,max(self.stride,round(self.window.session.fps*.5)))
        if nearby is not None:
            frame,image=nearby
            self.picture.setToolTip('')
            self.picture.setPixmap(QPixmap.fromImage(image))
            self.caption.setText(help_message('seek_preview.approximate',frame=frame))
            self.place()

    def request(self):
        w=self.window
        if self.closed or self.frame is None or not w.session.video_path or not w.seek_preview_check.isChecked():
            return
        path=Path(w.session.video_path)
        document=(str(path.resolve()),w.video_pts_generation)
        book=get_video_timeline(path)
        self.document=document
        seconds=(self.frame-1)/max(1.,float(w.session.fps))
        index=self.ready_index(book)
        if index is not None:
            seconds=index.frame_to_pts(self.frame)
        tool=w.decoder_ffmpeg_edit.text().strip() or 'ffmpeg'
        if self.tools is None or self.tools[0]!=tool:
            self.tools=(tool,resolve_ffmpeg_executable(tool))
        ffmpeg=self.tools[1]
        width=w.seek_preview_width.value()
        height=max(1,round(width*max(1,w.session.height)/max(1,w.session.width)))
        request=dict(document=document,path=str(path),epoch=getattr(book,'epoch',0),frame=self.frame,seconds=max(0.,seconds),
            width=width,height=height,token=self.token,cached_image=w.frame_cache.get(self.frame),
            ffmpeg=ffmpeg)
        request['neighbors']=[]
        neighbors=[self.frame-self.stride,self.frame+self.stride]
        if index is not None and self.frame in index.keyframes:
            position=bisect_left(index.keyframes,self.frame)
            neighbors=list(index.keyframes[max(0,position-1):position])+list(index.keyframes[position+1:position+2])
        for frame in neighbors:
            if 1<=frame<=int(w.slider.maximum()):
                seconds_nearby=index.frame_to_pts(frame) if index is not None else (frame-1)/max(1.,float(w.session.fps))
                neighbor=dict(request,frame=frame,seconds=max(0.,seconds_nearby),cached_image=w.frame_cache.get(frame))
                neighbor.pop('neighbors',None)
                request['neighbors'].append(neighbor)
        cached=self.worker.cached(request)
        self.current_request=request
        if cached is not None:
            self.worker.cancel()
            self.accept(dict(request,image=cached))
        else:
            self.show_message(help_message('seek_preview.loading'))
            self.refresh_cached_preview(document)
            self.worker.submit(request)

    def place(self):
        w=self.window
        self.popup.adjustSize()
        anchor=w.slider.mapToGlobal(QPoint(round(w.slider.x_for_frame(self.pointer_frame)),0))
        screen=QGuiApplication.screenAt(anchor) or QGuiApplication.primaryScreen()
        area=screen.availableGeometry()
        x=max(area.left(),min(anchor.x()-self.popup.width()//2,area.right()-self.popup.width()+1))
        y=max(area.top(),anchor.y()-self.popup.height()-6)
        self.popup.move(x,y)
        self.popup.show()

    def show_message(self,text):
        self.picture.clear()
        self.picture.setText(text)
        self.caption.setText(help_message('seek_preview.frame',frame=self.frame))
        self.place()

    def accept(self,result):
        w=self.window
        document=(str(Path(w.session.video_path).resolve()),w.video_pts_generation) if w.session.video_path else None
        if (self.closed or result['token']!=self.token or result['frame']!=self.frame
                or result['document']!=document or not w.seek_preview_check.isChecked()):
            return
        if result.get('error'):
            self.show_message(help_message('seek_preview.unavailable'))
            self.picture.setToolTip(help_message('seek_preview.error',error=result['error']))
            return
        self.picture.setToolTip('')
        self.picture.setPixmap(QPixmap.fromImage(result['image']))
        self.caption.setText(help_message('seek_preview.approximate',frame=result['frame']))
        self.place()

    def hide(self):
        self.popup.hide()
        self.frame=None;self.token+=1
        self.worker.cancel()

    def reset(self):
        self.hide()
        self.document=None
        self.worker.cancel(clear=True)

    def close(self):
        self.closed=True
        self.window.removeEventFilter(self)
        self.hide();self.worker.close()
