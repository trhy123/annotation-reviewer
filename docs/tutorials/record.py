"""Capture the actual, isolated Reviewer window, including its dialogs. No desktop capture."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

os.environ['QT_QPA_PLATFORM'] = 'offscreen'
os.environ['QT_SCALE_FACTOR'] = '1'
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from PySide6.QtCore import QPoint, QRect, QRectF, Qt, QTimer, QSortFilterProxyModel
from PySide6.QtGui import QFont, QFontDatabase, QImage, QPainter, QPainterPath, QPen, QColor, QPolygon
from PySide6.QtTest import QTest
from shiboken6 import isValid
from PySide6.QtWidgets import QApplication, QComboBox, QTabWidget, QMessageBox, QLineEdit, QAbstractSpinBox, QFileDialog, QInputDialog, QDialogButtonBox, QAbstractItemView

from app import config
from app.i18n import install, tr
from app.review_launch import install as open_replay
from ui.reviewer_controls import check_surface
from ui.region_panel import pixel


class TutorialFiles(QSortFilterProxyModel):
    """Only show the scripted path in the recorder's private Qt picker."""
    def __init__(self, parent, path):
        super().__init__(parent)
        self.allowed = {path, *path.parents}

    def filterAcceptsRow(self, row, parent):
        model = self.sourceModel()
        return Path(model.filePath(model.index(row, 0, parent))) in self.allowed


class Recorder:
    def __init__(self, window, path, fps=20, chapter="", keep=False):
        self.w = window
        self.api = window.reviewer_api
        self.pointer = QPoint(60, 40)
        self.down = False
        self.caption = ''
        self.keys = ''
        self.fps = fps
        self.chapter = chapter
        self.timeline = []
        self.destination = Path(path) if path else None
        self.keep = keep
        self.title_height = 28
        self.popup = None
        self.picker = None
        self.encoder = None
        if path is None:
            return
        self.frame = QImage(window.width(), window.height()+self.title_height+54, QImage.Format_RGB32)
        if keep:
            path = self.destination.with_suffix('.clean.mp4')
            if path.exists() or self.destination.with_suffix('.timeline.json').exists():
                raise FileExistsError(path)
        self.encoder = subprocess.Popen(['ffmpeg','-v','error','-n','-f','rawvideo','-s',
            f'{self.frame.width()}x{self.frame.height()}','-pix_fmt','bgra','-r',str(fps),'-i','pipe:0',
            '-c:v','libx264','-threads','5','-preset','veryfast','-crf','16','-pix_fmt','yuv420p',
            '-movflags','+frag_keyframe+empty_moov','-g',str(2*fps),str(path)], stdin=subprocess.PIPE)
        self.count = 0
        self.modal = None
        self.start = time.monotonic()
        self.timer = QTimer(interval=max(10,round(800/fps)))
        self.timer.timeout.connect(self.capture)
        self.timer.start()

    def call(self, op, **params):
        if op in self.api.capabilities()['actions']:
            params.update(revision=self.api.revision(), allow_actions=True)
        return self.api.call(op, **params)

    def popup_position(self, widget, popup):
        pos=self.offset(widget.window())+widget.mapTo(widget.window(),QPoint(0,widget.height()))
        if pos.y()+popup.height()>self.frame.height()-54:
            pos.setY(max(0,pos.y()-popup.height()-widget.height()))
        pos.setX(max(0,min(pos.x(),self.frame.width()-popup.width())))
        return pos

    def offset(self, win):
        if self.popup and win is self.popup[0]:
            return self.popup[1]
        if win is QApplication.activePopupWidget() and isinstance(win.parentWidget(),QComboBox):
            return self.popup_position(win.parentWidget(),win)
        pos=self.w.rect().center()-win.rect().center()
        if win is getattr(getattr(self.w, 'identity_review', None), 'merge_dialog', None):
            # Leave the centre of the video visible while comparing candidates.
            pos.setX(self.w.width() - win.width() - 8)
        return QPoint(max(0,pos.x()),max(0,pos.y())+self.title_height)

    def capture(self):
        target = int((time.monotonic()-self.start)*self.fps)
        if target <= self.count:
            return
        self.frame.fill(QColor('#122437'))
        with QPainter(self.frame) as p:
            surfaces = [self.w]
            if self.w.script_dialog and self.w.script_dialog.isVisible():
                surfaces.append(self.w.script_dialog)
            for dialog in (self.w.inference_ui.dialog, self.w.export_settings_dialog,
                           self.w.export_progress_dialog, getattr(self.w, 'event_types_dialog', None),
                           getattr(self.w, 'boutlist_dialog', None),getattr(self.w, 'clip_dialog',None),
                           getattr(self.w, '_tracking_delete_dialog', None),
                           getattr(getattr(self.w, 'identity_review', None), 'merge_dialog', None),
                           getattr(self.w, '_merge_overlap_dialog', None)):
                if dialog and dialog.isVisible() and dialog not in surfaces:
                    surfaces.append(dialog)
            modal = QApplication.activeModalWidget()
            # The file-matching selector is a protected input dialog. Keep recording
            # the underlying window without capturing or answering that prompt.
            if modal and modal not in surfaces and not isinstance(modal, QInputDialog):
                surfaces.append(modal)
            if modal is not self.modal:
                self.modal = modal
                if modal:
                    print('Dialog',modal.windowTitle(),flush=True)
                    if isinstance(modal,QMessageBox) and modal.standardButtons()==QMessageBox.Ok:
                        ok = modal.button(QMessageBox.Ok)
                        self.pointer = self.offset(modal)+ok.mapTo(modal,ok.rect().center())
                        QTimer.singleShot(1200,ok.click)
            if (self.picker is not None and isValid(self.picker) and self.picker.isWindow() and self.picker.isVisible()
                    and self.picker not in surfaces):
                surfaces.append(self.picker)
            for surface in surfaces:
                # The boutlist is a parentless window. Only record this instance's own table.
                owner = self.w
                if (surface is getattr(self.w, 'boutlist_dialog', None)
                        and surface.main_window is self.w and not surface.property('reviewerPrivate')):
                    owner = surface
                hidden = [] if surface is self.picker and surface is not self.w else check_surface(owner, surface)
                pos = self.offset(surface)
                if surface is not self.w:
                    p.fillRect(0,0,self.w.width(),self.frame.height()-54,QColor(0,0,0,70))
                bar = QRect(pos.x(),pos.y()-self.title_height,surface.width(),self.title_height)
                if surface is not self.w:
                    p.save()
                    p.setRenderHint(QPainter.Antialiasing)
                    body = QRectF(bar.x(),bar.y(),surface.width(),surface.height()+bar.height())
                    p.setPen(Qt.NoPen)
                    p.setBrush(QColor(0,0,0,10))
                    for spread in range(1,13):
                        p.drawRoundedRect(body.adjusted(-spread,4-spread,spread,4+spread),9+spread,9+spread)
                    border = QPainterPath()
                    border.addRoundedRect(body,9,9)
                    p.setClipPath(border)
                title = surface.windowTitle()
                terminal = surface.property('tutorialTerminal')
                table = title.startswith(('External results viewer   /   ', 'External CSV viewer   /   '))
                if terminal:
                    title = 'Terminal' + ('   /   ' + title if not title.startswith(('Terminal', 'Local Python')) else '')
                elif table:
                    title = title.partition('/')[2].strip()
                tint = '#21282f' if terminal else '#104e42' if table else '#dde6ef'
                p.fillRect(bar,QColor(tint))
                p.setPen(QColor('#ffffff' if terminal or table else '#172a3c'))
                title = p.fontMetrics().elidedText(title,Qt.ElideRight,max(1,bar.width()-48))
                p.drawText(bar.adjusted(9,0,-34,0),Qt.AlignVCenter|Qt.AlignLeft,title)
                p.drawText(bar.adjusted(0,0,-10,0),Qt.AlignVCenter|Qt.AlignRight,'×')
                p.drawPixmap(pos,surface.grab())
                for rect in hidden:
                    p.fillRect(rect.translated(pos),Qt.black)
                if surface is not self.w:
                    p.setClipping(False)
                    p.setPen(QPen(QColor(tint if terminal or table else '#8295a8'),1.2))
                    p.setBrush(Qt.NoBrush)
                    p.drawPath(border)
                    p.restore()
            if self.popup and self.popup[0].isVisible():
                p.drawPixmap(self.popup[1],self.popup[0].grab())
            elif (popup := QApplication.activePopupWidget()) is not None and popup.isVisible():
                combo = popup.parentWidget()
                if isinstance(combo,QComboBox) and combo.window() in surfaces and not combo.property('reviewerPrivate'):
                    try:
                        blocked = check_surface(self.w,combo)
                    except (PermissionError,ValueError):
                        blocked = True
                    if not blocked:
                        p.drawPixmap(self.popup_position(combo,popup),popup.grab())
            if self.keep:
                state = dict(caption=self.caption,keys=self.keys,x=self.pointer.x(),y=self.pointer.y(),down=self.down)
                if not self.timeline or any(self.timeline[-1][k]!=v for k,v in state.items()):
                    self.timeline.append(dict(frame=self.count,**state))
            else:
                draw_overlay(p,self.frame.width(),self.frame.height(),self.caption,self.keys,
                             self.pointer.x(),self.pointer.y(),self.down)
        while self.count < target:
            self.encoder.stdin.write(self.frame.constBits())
            self.count += 1

    def finish(self, *, render=True):
        if self.encoder is None:
            return
        self.timer.stop()
        self.encoder.stdin.close()
        if self.encoder.wait():
            raise RuntimeError('FFmpeg failed')
        if self.keep and self.timeline:
            timeline = self.destination.with_suffix('.timeline.json')
            timeline.write_text(json.dumps(dict(fps=self.fps,chapter=self.chapter,
                                           clean=self.destination.with_suffix('.clean.mp4').name,events=self.timeline),
                                           indent=2,ensure_ascii=False),encoding='utf8')
            if render and sys.exc_info()[0] is None:
                compose(timeline,self.destination)
        print(self.count,'frames,',self.count/self.fps,'seconds, wall time',round(time.monotonic()-self.start,2))

    def wait(self, seconds=.8, until=None):
        end = time.monotonic()+seconds
        while time.monotonic() < end:
            QTest.qWait(15)
            time.sleep(.003)
            if until and until():
                return
        if until:
            raise TimeoutError(self.caption)

    def say(self, text):
        print(text,flush=True)
        self.caption = text
        if self.encoder:
            self.wait(.65)

    def move(self, widget, pt=None):
        if self.encoder is None:
            return
        dest = self.offset(widget.window())+widget.mapTo(widget.window(),pt or widget.rect().center())
        start = self.pointer
        for i in range(1,13):
            x = i/12
            self.pointer = start+(dest-start)*(x*x*(3-2*x))
            self.wait(.031)
        if widget is not self.w.canvas:
            QTest.mouseMove(widget,pt or widget.rect().center())

    def show_choices(self, widget, index):
        if not widget.isEnabled() or not 0<=index<widget.count():
            raise ValueError('Unavailable combo choice.')
        widget.showPopup()
        try:
            view=widget.view()
            item=widget.model().index(index,widget.modelColumn(),widget.rootModelIndex())
            view.scrollTo(item)
            popup=view.window()
            pos=self.popup_position(widget,popup)
            self.popup=(popup,pos)
            self.wait(.28)
            self.move(view.viewport(),view.visualRect(item).center())
            view.setCurrentIndex(item)
            self.wait(.35)
        finally:
            self.popup=None
            widget.hidePopup()

    def browse(self, path, button=None, *, save=False):
        path = Path(path).resolve()
        if not self.encoder:
            return str(path)
        if not save and not path.exists():
            raise FileNotFoundError(path)
        if save and path.exists():
            raise FileExistsError(path)
        if button and button.isVisible():
            self.move(button)
            button.setDown(True)
            self.wait(.15)
            button.setDown(False)
            if button is self.w.inference_model_browse_btn and button.menu():
                menu = button.menu()
                choice = next(a for a in menu.actions() if a.text()==tr('Choose inference model'))
                menu.popup(button.mapToGlobal(QPoint(0,button.height())))
                pos = self.offset(button.window())+button.mapTo(button.window(),QPoint(0,button.height()))
                pos.setX(min(pos.x(),self.frame.width()-menu.width()))
                self.popup = (menu,pos)
                try:
                    self.wait(.35)
                    self.move(menu,menu.actionGeometry(choice).center())
                    menu.setActiveAction(choice)
                    self.wait(.45)
                finally:
                    self.popup = None
                    menu.hide()
        picker = QFileDialog(self.w, tr('Save as...') if save else tr('Select'))
        picker.setOption(QFileDialog.DontUseNativeDialog)
        picker.setOption(QFileDialog.DontUseCustomDirectoryIcons)
        picker.setSidebarUrls([])
        picker.setProxyModel(TutorialFiles(picker,path))
        picker.setDirectory(str(path.parent))
        if not save:
            picker.selectFile(str(path))
        picker.setFileMode(QFileDialog.Directory if path.is_dir() else
                           QFileDialog.AnyFile if save else QFileDialog.ExistingFile)
        if save:
            picker.setAcceptMode(QFileDialog.AcceptSave)
        picker.resize(660,400)
        previous_picker = self.picker
        self.picker = picker
        try:
            picker.show()
            self.wait(.3)
            if save:
                edit = picker.findChild(QLineEdit, 'fileNameEdit')
                self.move(edit)
                edit.clear()
                for ch in path.name:
                    edit.insert(ch)
                    self.wait(.045)
            else:
                view = next(v for v in picker.findChildren(QAbstractItemView)
                            if v.isVisible() and v.model() == picker.proxyModel())
                model = view.model()
                item = lambda: model.mapFromSource(model.sourceModel().index(str(path)))
                self.wait(5, lambda: item().isValid())
                item = item()
                view.setRootIndex(item.parent())
                view.scrollTo(item)
                pos = view.visualRect(item).center()
                self.move(view.viewport(),pos)
                QTest.mouseClick(view.viewport(),Qt.LeftButton,pos=pos)
            self.wait(.4)
            buttons = picker.findChild(QDialogButtonBox)
            ok = next(b for b in buttons.buttons() if buttons.buttonRole(b)==QDialogButtonBox.AcceptRole)
            self.move(ok)
            if [Path(p).resolve() for p in picker.selectedFiles()] != [path] or not ok.isEnabled():
                raise ValueError('Unexpected tutorial file selection.')
            ok.click()
            if not picker.result():
                raise ValueError('Could not select tutorial file.')
            return str(path)
        finally:
            self.picker = previous_picker
            picker.close()
            picker.deleteLater()

    def open_source(self, kind, path):
        if self.encoder and not self.w.file_tab_widget.isVisible():
            self.control('command_mode_tabs','index',self.w.command_mode_tabs.indexOf(self.w.file_tab_widget))
        button = self.w.file_video_select_btn if kind=='video' else self.w.file_annotation_select_btn
        return self.call('open_file',kind=kind,path=self.browse(path,button))

    def control(self, name, verb='click', value=None):
        print(name,flush=True)
        widget = self.api._widget(name)
        if not widget.isVisible():
            self.call('control',name=name,verb='reveal')
            QTest.qWait(25)
        if self.encoder is None:
            return self.call('control',name=name,verb=verb,value=value)
        if verb=='text' and name in ('inference_model_edit','inference_output_edit','script.destination'):
            button = {'inference_model_edit':self.w.inference_model_browse_btn,
                      'inference_output_edit':self.w.inference_output_browse_btn}.get(name)
            if name=='script.destination':
                button = self.w.script_dialog.browse_destination
            value = self.browse(value,button,save=name=='script.destination')
            return self.call('control',name=name,verb=verb,value=value)
        if isinstance(widget,QTabWidget):
            self.move(widget.tabBar(),widget.tabBar().tabRect(value).center())
        else:
            self.move(widget)
        if isinstance(widget,QComboBox) and verb=='index':
            self.show_choices(widget,value)
        if verb in ('text', 'value') and isinstance(widget, (QLineEdit, QAbstractSpinBox)):
            edit = widget if isinstance(widget, QLineEdit) else widget.lineEdit()
            edit.setFocus()
            edit.selectAll()
            self.wait(.15)
            edit.clear()
            self.wait(.14)
            for ch in str(value):
                edit.insert(ch)
                self.wait(.045)
        self.down = True
        self.wait(.15)
        try:
            result = self.call('control',name=name,verb=verb,value=value)
        finally:
            self.down = False
        self.wait(.55)
        return result

    def seek(self, frame):
        self.call('seek',frame=frame)
        self.wait(10,lambda:self.w.current_frame==frame and self.w.canvas.overlay_frame_id==frame)

    def point(self, x,y, dx=0,dy=0):
        canvas = self.w.canvas
        self.move(canvas,pixel(canvas,x,y).toPoint())
        self.down = True
        self.wait(.13)
        if dx or dy:
            QTest.mousePress(canvas,Qt.LeftButton,pos=pixel(canvas,x,y).toPoint())
            for i in range(1,16):
                pos = pixel(canvas,x+dx*i/15,y+dy*i/15).toPoint()
                self.pointer = self.offset(self.w)+canvas.mapTo(self.w,pos)
                QTest.mouseMove(canvas,pos)
                self.wait(.04)
            QTest.mouseRelease(canvas,Qt.LeftButton,pos=pos)
        else:
            self.call('canvas',frame=self.w.current_frame,points=[[x,y]])
        self.down = False
        self.wait(.7)


def draw_overlay(p,width,height,caption,keys,x,y,down):
    p.setPen(Qt.white)
    if keys:
        p.setFont(QFont('Segoe UI',12))
        badge = QRect(16,40,p.fontMetrics().horizontalAdvance(keys)+28,36)
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0,0,0,172))
        p.drawRoundedRect(badge,9,9)
        p.restore()
        p.drawText(badge,Qt.AlignCenter,keys)
    p.setFont(QFont('Microsoft YaHei',15))
    p.drawText(0,height-54,width,54,Qt.AlignCenter,caption)
    p.translate(QPoint(x,y))
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(QPen(QColor('#fcac16'),3 if down else 1))
    p.setBrush(QColor(255,187,0,105 if down else 38))
    p.drawEllipse(QPoint(),14,14)
    p.setPen(QPen(Qt.black,1.4))
    p.setBrush(Qt.white)
    p.drawPolygon(QPolygon([QPoint(x,y) for x,y in [(0,0),(3,19),(7,14),(12,22),(15,20),(11,12),(18,11)]]))


def hold_lengths(data, frame_count):
    """Map each recorded pause to its requested duration, in frames."""
    result = {}
    end = 0
    for hold in data.get('holds', []):
        start, seconds, *changed = hold
        original = max(1, round(seconds * data['fps']))
        length = max(1, round((changed[0] if changed else seconds) * data['fps']))
        if len(changed)>1 or start < end or start + original > frame_count or min([seconds, *changed]) < 0:
            raise ValueError(f'Invalid or overlapping pause at frame {start}')
        result[start] = original, length
        end = start + original
    return result


def compose(timeline,output):
    import cv2
    data = json.loads(timeline.read_text(encoding='utf8'))
    fps = data['fps']
    src = timeline.with_name(data['clean']) if 'clean' in data else timeline.with_suffix('').with_suffix('.clean.mp4')
    cap = cv2.VideoCapture(str(src))
    w,h = (int(cap.get(k)) for k in (3,4))
    if not cap.isOpened() or output.exists():
        raise ValueError('Need the clean recording and a new output path.')
    holds = hold_lengths(data, int(cap.get(cv2.CAP_PROP_FRAME_COUNT)))
    proc = subprocess.Popen(['ffmpeg','-v','error','-n','-f','rawvideo','-s',f'{w}x{h}',
        '-pix_fmt','bgra','-r',str(fps),'-i','pipe:0','-c:v','libx264','-threads','5',
        '-preset','veryfast','-crf','17','-pix_fmt','yuv420p','-movflags','+faststart',str(output)],stdin=subprocess.PIPE)
    try:
        if data.get('chapter'):
            title = QImage(w,h,QImage.Format_RGB32)
            title.fill(QColor('#123651'))
            with QPainter(title) as p:
                font = QFont('Microsoft YaHei' if not data['chapter'].isascii() else 'Segoe UI',32)
                font.setBold(True)
                p.setFont(font)
                p.setPen(Qt.white)
                p.drawText(title.rect().adjusted(60,0,-60,0),Qt.AlignCenter|Qt.TextWordWrap,data['chapter'])
            for _ in range(2*fps):
                proc.stdin.write(title.constBits())
        index = n = skip_until = 0
        events = data['events']
        while True:
            ok,bgr = cap.read()
            if not ok:
                break
            while index+1<len(events) and events[index+1]['frame']<=n:
                index+=1
            if n < skip_until:
                n += 1
                continue
            frame = QImage(bgr.data,w,h,bgr.strides[0],QImage.Format_BGR888).convertToFormat(QImage.Format_RGB32)
            with QPainter(frame) as p:
                draw_overlay(p,w,h,**{k:v for k,v in events[index].items() if k!='frame'})
            original, length = holds.get(n, (1, 1))
            if length < original:
                skip_until = n + original - length + 1
            for _ in range(1 + max(0, length - original)):
                proc.stdin.write(frame.constBits())
            n+=1
        if not n:
            raise ValueError('Empty recording.')
    finally:
        cap.release()
        proc.stdin.close()
        if proc.wait():
            raise RuntimeError('Composition failed.')


def tutorial_app():
    app = QApplication([])
    app.setStyle('Fusion')
    if sys.platform == 'win32':
        fonts = Path(os.environ.get('WINDIR', 'C:/Windows'))/'Fonts'
        for name in ('msyh.ttc','segoeui.ttf','seguisym.ttf'):
            QFontDatabase.addApplicationFont(str(fonts/name))
        font = QFont('Microsoft YaHei',9)
        font.setFamilies(['Microsoft YaHei','Segoe UI','Segoe UI Symbol'])
        app.setFont(font)
    return app


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--video', type=Path)
    source = parser.add_mutually_exclusive_group()
    source.add_argument('--annotation', type=Path)
    source.add_argument('--model', type=Path)
    source.add_argument('--replay', type=Path)
    source.add_argument('--steps', type=Path)
    parser.add_argument('--output',type=Path,help='New MP4. Omit with --steps for execution only.')
    parser.add_argument('--fps',type=int,choices=range(1,61),default=20)
    parser.add_argument('--language',choices=['en','zh_CN'],default='zh_CN')
    parser.add_argument('--light',action='store_true')
    parser.add_argument('--bumblebee',action='store_true',help='Use the bumblebee class for custom steps')
    parser.add_argument('--chapter',default='')
    parser.add_argument('--keep',action='store_true',help='Keep clean footage and editable captions/pointer events')
    parser.add_argument('--compose',type=Path,help='Rebuild from a timeline JSON and its clean MP4')
    args = parser.parse_args()
    if args.compose:
        if not args.output:
            parser.error('Choose a new MP4.')
        app = tutorial_app()
        compose(args.compose,args.output)
        return
    if not args.steps and not args.replay and not (args.video and (args.annotation or args.model)):
        parser.error('Use --steps, --replay or --video with --model or --annotation.')
    if not args.steps and not args.output:
        parser.error('Choose an MP4 output with --output.')
    if not all(shutil.which(k) for k in ('ffprobe','ffmpeg')):
        parser.error('Install FFmpeg and FFprobe.')
    if args.output:
        if args.output.exists():
            parser.error('Choose a new MP4 path.')
        args.output.parent.mkdir(exist_ok=True,parents=True)
    with tempfile.TemporaryDirectory() as scratch:
        config.SETTINGS_INI_PATH = Path(scratch)/'settings.ini'
        source = (ROOT/'settings.windows.ini').read_text(encoding='utf-8-sig')
        source = source.replace('render_mode=mpv_gl','render_mode=cpu_frames').replace('language=en','language='+args.language)
        if args.light:
            source = source.replace('theme=system','theme=light')
        if not args.steps or args.bumblebee:
            source = source.replace('=bee\n','=bumblebee\n')
        source = source.replace('recovery_dir=', 'recovery_dir='+Path(scratch,'recovery').as_posix())
        for program in ('ffmpeg','ffprobe'):
            source = source.replace('runtime/bin/'+program+'.exe',Path(shutil.which(program)).as_posix())
        config.SETTINGS_INI_PATH.write_text(source,encoding='utf-8')
        app = tutorial_app()
        install(app,args.language)
        from ui.window import MainWindow
        w = MainWindow(raster_only=True)
        assert Path(w.settings.fileName()).resolve()==config.SETTINGS_INI_PATH.resolve()
        w.resize(1460,940)
        w.show()
        QTest.qWait(300)
        rec = Recorder(w,args.output,args.fps,args.chapter,args.keep or bool(args.chapter))
        try:
            if args.steps:
                from steps import run_steps
                run_steps(rec,args.steps)
            elif args.replay:
                rec.say('只读回放   ·   左侧为操作前，右侧为操作后')
                dialog = open_replay(w,['--replay',str(args.replay.resolve()),'--replay-play'])
                rec.wait(90,lambda:dialog.worker is None)
                if not dialog.replay.model:
                    raise RuntimeError(dialog.status.text())
                rec.wait(3600,lambda:not dialog.replay.timer.isActive())
                rec.wait(2)
            else:
                from bumblebee import demo
                demo(rec,args)
        finally:
            rec.finish()
        if w.script_dialog:
            w.script_dialog.reject()
        if w.session.dirty:
            for _ in range(len(w.session.commands)):
                rec.call('undo')
        w.close()
        QTest.qWait(150)


if __name__ == '__main__':
    main()
