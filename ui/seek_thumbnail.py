"""Non-activating, two-level video previews independent of formal navigation."""
from app.i18n import tr
from bisect import bisect_right
from collections import deque
from pathlib import Path
import math
import time
from PySide6.QtCore import QObject, QPoint, QRectF, Qt, QEvent, QTimer
from PySide6.QtGui import QGuiApplication, QPixmap
from PySide6.QtWidgets import QApplication, QFrame, QVBoxLayout
from ui.widgets import QLabel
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
        self.document_key=None
        self.tools=None
        self.exact_index=None
        self.exact_index_seekable=False
        self.current_request=None
        self.last_motion=None
        self.last_fine_at=0.
        self.worker=SeekThumbnailWorker(self)
        self.worker.completed.connect(self.accept)
        self.worker.cache_ready.connect(self.refresh_cached_preview)
        self.fine_timer=QTimer(self)
        self.fine_timer.setSingleShot(True)
        self.fine_timer.timeout.connect(self.request)
        self.background_timer=QTimer(self)
        self.background_timer.setInterval(300)
        self.background_timer.timeout.connect(self.preload_when_idle)
        self.background_timer.start()
        QApplication.instance().installEventFilter(self)
        self.popup=QFrame(window,Qt.WindowType.ToolTip | Qt.WindowType.WindowDoesNotAcceptFocus | Qt.WindowType.WindowTransparentForInput)
        self.popup.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.popup.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.popup.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.popup.setFrameShape(QFrame.Shape.Box)
        layout=QVBoxLayout(self.popup);layout.setContentsMargins(3,3,3,3);layout.setSpacing(1)
        self.picture=QLabel();self.picture.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.caption=QLabel();self.caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.picture);layout.addWidget(self.caption)

    def preview_allowed(self):
        active=QApplication.activeWindow()
        return (not self.closed and QApplication.activeModalWidget() is None
                and QApplication.activePopupWidget() is None
                and (active in (self.window,self.window.canvas)
                     if active is not None else self.window.isActiveWindow()))

    @staticmethod
    def ready_index(book):
        if book is not None and book.future.done() and not book.future.cancelled():
            try:
                return book.future.result()
            except Exception:
                pass
        return None

    def make_request(self,frame, *, local=None):
        w=self.window
        if not w.session.video_path:
            return None
        path=Path(w.session.video_path)
        key=(str(path),w.video_pts_generation)
        if key!=self.document_key:
            self.document_key=key
            self.document=(str(path.resolve()),w.video_pts_generation)
        book=get_video_timeline(path)
        index=self.ready_index(book)
        if index is not self.exact_index:
            self.exact_index=index
            self.exact_index_seekable=bool(index is not None and index.seekable)
        seconds=index.frame_to_pts(frame) if index is not None else (frame-1)/max(1.,float(w.session.fps))
        tool=w.decoder_ffmpeg_edit.text().strip() or 'ffmpeg'
        if self.tools is None or self.tools[0]!=tool:
            self.tools=(tool,resolve_ffmpeg_executable(tool))
        source_w,source_h=max(1,w.session.width),max(1,w.session.height)
        if local is None:
            local=bool(QApplication.keyboardModifiers() & Qt.KeyboardModifier.ControlModifier)
        view={}
        view_w,view_h=source_w,source_h
        if local:
            canvas=w.canvas
            canvas._update_rects()
            visible=canvas._draw_rect.intersected(QRectF(canvas.rect()))
            if visible.isEmpty():
                view=dict(local=True,crop=(0,0,0,0),quad=())
            else:
                if getattr(canvas, 'local_view', None) is not None:
                    start, end = (canvas.widget_to_video_float(p, allow_outside=True, output=True)
                                  for p in (visible.topLeft(), visible.bottomRight()))
                    try:
                        (x, y), (r, b) = canvas.local_view.bounds(start, end)
                    except ValueError:
                        return
                    points = [canvas.display_to_source_float(*p) for p in ((x,y),(r,y),(r,b),(x,b))]
                else:
                    points=[canvas.widget_to_source_float(p,allow_outside=True) for p in
                            (visible.topLeft(),visible.topRight(),visible.bottomRight(),visible.bottomLeft())]
                quad=tuple(round(value,4) for point in points for value in point)
                left=max(0,min(source_w,math.floor(min(p[0] for p in points))))
                top=max(0,min(source_h,math.floor(min(p[1] for p in points))))
                right=max(left,min(source_w,math.ceil(max(p[0] for p in points))))
                bottom=max(top,min(source_h,math.ceil(max(p[1] for p in points))))
                view=dict(local=True,crop=(left,top,right-left,bottom-top),quad=quad)
                view_w,view_h=visible.width(),visible.height()
        scale=min(min(240,w.seek_preview_width.value())/view_w,135/view_h)
        width,height=max(1,round(view_w*scale)),max(1,round(view_h*scale))
        request=dict(document=self.document,path=str(path),epoch=getattr(book,'epoch',0),
                    frame=int(frame),seconds=max(0.,seconds),width=width,height=height,
                    token=self.token,ffmpeg=self.tools[1],**view)
        if index is not None and book.active and 1 <= frame <= index.frame_count:
            request['exact_ordinal'] = int(frame)
            if self.exact_index_seekable:
                request['expected_pts'] = index.raw_pts[frame-1]
                position = bisect_right(index.keyframes, frame) - 1
                if position >= 0 and index.keyframes[position] > 1:
                    anchor = index.keyframes[position]
                    # Start before the keyframe so MPEG-TS seeking cannot skip it.
                    seek_pts = index.raw_pts[anchor-1] - .05
                    if seek_pts > index.raw_pts[0]:
                        request['seek_pts'] = seek_pts
        return request

    def hover(self,frame):
        w=self.window
        if not self.preview_allowed() or not w.seek_preview_check.isChecked() or not w.session.video_path:
            self.hide()
            return
        frame=max(1,min(int(w.slider.maximum()),int(frame)))
        self.pointer_frame=frame
        now=time.monotonic()
        x=w.slider.x_for_frame(frame)
        slow=(self.last_motion is not None and now>self.last_motion[0]
              and abs(x-self.last_motion[1])/(now-self.last_motion[0])<160)
        self.last_motion=(now,x)
        request=self.make_request(frame)
        if (frame==self.frame and self.current_request is not None
                and self.worker.view_key(request)==self.worker.view_key(self.current_request)):
            self.place()
            return
        self.frame=frame
        self.token+=1
        request['token']=self.token
        self.current_request=request
        self.worker.allow_background(False)
        if not slow:
            self.worker.cancel()
        if not self.refresh_cached_preview(self.document):
            self.show_message(help_message('seek_preview.loading'))
        self.fine_timer.start(0 if slow and now-self.last_fine_at>=.25 else 90)

    def eventFilter(self,watched,event):
        kind=event.type()
        if watched is self.window and kind in (QEvent.Type.Hide,QEvent.Type.WindowDeactivate):
            self.hide()
        elif watched is self.window.slider and kind==QEvent.Type.Leave:
            self.hide()
        elif self.frame is not None and kind==QEvent.Type.MouseMove:
            slider=self.window.slider
            point=slider.mapFromGlobal(event.globalPosition().toPoint())
            if not slider.rect().contains(point) or point.y()>slider.height()//2:
                self.hide()
        return False

    def configure(self):
        self.reset()

    def preload_when_idle(self):
        w=self.window
        if self.frame is not None and self.preview_allowed() and self.current_request is not None:
            request = self.make_request(self.frame)
            if (request is not None and request.get('exact_ordinal') is not None
                    and (request['epoch'], request['exact_ordinal']) !=
                    (self.current_request['epoch'], self.current_request.get('exact_ordinal'))
                    and not self.fine_timer.isActive()):
                self.fine_timer.start(0)
        idle=(not self.closed and w.seek_preview_check.isChecked() and w.session.video_path is not None
              and not getattr(w,'_loading_depth',0) and getattr(w,'_active_document_load',None) is None
              and not w.playback_is_running() and w.exact_paused_pending_frame is None
              and w.mpv_gl_pending_frame is None and w.mpv_gl_queued_frame is None
              and self.frame is None and not w.tracking_controller.running and not w.tracking_controller.busy)
        if not idle:
            self.worker.allow_background(False)
            return
        book=get_video_timeline(w.session.video_path)
        index=self.ready_index(book)
        if index is None or not book.active:
            self.worker.allow_background(False)
            return
        sample=self.make_request(1,local=False)
        if sample is None or not sample['ffmpeg']:
            return
        scope=(sample['document'],sample['epoch'],sample['width'],sample['height'])
        if self.worker.base_scope!=scope:
            for key in ('exact_ordinal', 'expected_pts', 'seek_pts'):
                sample.pop(key, None)
            maximum=min(int(w.slider.maximum()),index.frame_count)
            frames=sorted({1+round(i*(maximum-1)/255) for i in range(256)})
            order=frames[:1]+frames[-1:] if len(frames)>1 else frames
            intervals=deque([(1,len(frames)-2)])
            while intervals:
                first,last=intervals.popleft()
                if first>last:continue
                mid=(first+last)//2
                order.append(frames[mid])
                intervals.extend(((first,mid-1),(mid+1,last)))
            requests=[dict(sample,frame=f,seconds=index.frame_to_pts(f)) for f in order]
            self.worker.set_baseline(requests)
        self.worker.allow_background(True)

    def refresh_cached_preview(self,document):
        request=self.current_request
        if (not self.preview_allowed() or self.frame is None or request is None
                or document!=self.document or not self.window.seek_preview_check.isChecked()):
            return False
        if self.document_key!=(str(self.window.session.video_path),self.window.video_pts_generation):
            return False
        cached=self.worker.cached(request,include_base=False)
        if cached is not None:
            self.show_image(self.frame,cached,exact=self.worker.is_exact(request))
            return True
        nearby=self.worker.nearest_cached(request,baseline_only=not request.get('local',False))
        if nearby is None:
            nearby=self.worker.nearest_cached(request)
        if nearby is None:
            return False
        frame,image=nearby
        self.show_image(frame,image,exact=(frame==self.frame and self.worker.is_exact(request)))
        return True

    def request(self):
        if not self.preview_allowed() or self.frame is None or not self.window.seek_preview_check.isChecked():
            self.hide()
            return
        request=self.make_request(self.frame)
        if request is None:return
        request['accurate']=True
        self.current_request=dict(request)
        cached=self.worker.cached(request,include_base=False)
        self.last_fine_at=time.monotonic()
        if cached is not None:
            self.accept(dict(request,image=cached,exact=self.worker.is_exact(request)))
        else:
            request['cached_image']=self.window.frame_cache.get(self.frame)
            book=get_video_timeline(self.window.session.video_path)
            request['cached_exact']=bool(book is not None and book.active)
            self.worker.submit(request)

    def place(self):
        if not self.preview_allowed() or self.frame is None:
            return
        w=self.window
        self.popup.adjustSize()
        anchor=w.slider.mapToGlobal(QPoint(round(w.slider.x_for_frame(self.pointer_frame)),0))
        screen=QGuiApplication.screenAt(anchor) or QGuiApplication.primaryScreen()
        area=screen.availableGeometry()
        x=max(area.left(),min(anchor.x()-self.popup.width()//2,area.right()-self.popup.width()+1))
        y=max(area.top(),anchor.y()-self.popup.height()-6)
        self.popup.move(x,y)
        self.popup.show()

    def show_image(self,frame,image, *, exact=False):
        self.picture.setToolTip(tr(''))
        self.picture.setPixmap(QPixmap.fromImage(image).scaledToWidth(self.window.seek_preview_width.value(),Qt.TransformationMode.SmoothTransformation))
        self.caption.setText(help_message('seek_preview.frame' if exact else 'seek_preview.approximate',frame=frame))
        self.place()

    def show_message(self,text):
        self.picture.clear();self.picture.setText(tr(text))
        self.caption.setText(help_message('seek_preview.frame',frame=self.frame))
        self.place()

    def accept(self,result):
        if (not self.preview_allowed() or result['token']!=self.token or result['frame']!=self.frame
                or result['document']!=self.document or not self.window.seek_preview_check.isChecked()):
            return
        if result.get('error'):
            if not self.refresh_cached_preview(self.document):
                self.show_message(help_message('seek_preview.unavailable'))
            self.picture.setToolTip(help_message('seek_preview.error',error=result['error']))
            return
        self.show_image(result['frame'],result['image'],exact=result.get('exact',False))

    def hide(self):
        self.popup.hide()
        self.fine_timer.stop()
        self.frame=None;self.token+=1
        self.current_request=None;self.last_motion=None
        self.worker.cancel()

    def reset(self):
        self.hide()
        self.document=None;self.document_key=None
        self.exact_index=None;self.exact_index_seekable=False
        self.worker.cancel(clear=True)

    def close(self):
        self.closed=True
        self.background_timer.stop()
        QApplication.instance().removeEventFilter(self)
        self.hide();self.worker.close()
