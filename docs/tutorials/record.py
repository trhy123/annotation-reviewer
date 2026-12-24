"""Capture the actual, isolated Reviewer window, including its dialogs. No desktop capture."""
import argparse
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
from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QFont, QFontDatabase, QImage, QPainter, QPen, QColor, QPolygon
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QTabWidget, QMessageBox

from app import config
from app.i18n import install
from app.review_launch import install as open_replay
from ui.reviewer_controls import check_surface
from ui.region_panel import pixel


class Recorder:
    def __init__(self, window, path):
        self.w = window
        self.api = window.reviewer_api
        self.pointer = QPoint(60, 40)
        self.down = False
        self.caption = ''
        self.frame = QImage(window.width(), window.height()+54, QImage.Format_RGB32)
        self.encoder = subprocess.Popen(['ffmpeg','-v','error','-n','-f','rawvideo','-s',
            f'{self.frame.width()}x{self.frame.height()}','-pix_fmt','bgra','-r','20','-i','pipe:0',
            '-c:v','libx264','-threads','5','-preset','veryfast','-crf','16','-pix_fmt','yuv420p',
            '-movflags','+frag_keyframe+empty_moov','-g','40',str(path)], stdin=subprocess.PIPE)
        self.count = 0
        self.modal = None
        self.start = time.monotonic()
        self.timer = QTimer(interval=40)
        self.timer.timeout.connect(self.capture)
        self.timer.start()

    def call(self, op, **params):
        if op in self.api.capabilities()['actions']:
            params.update(revision=self.api.revision(), allow_actions=True)
        return self.api.call(op, **params)

    def offset(self, win):
        return self.w.rect().center()-win.rect().center()

    def capture(self):
        target = int((time.monotonic()-self.start)*20)
        if target <= self.count:
            return
        self.frame.fill(QColor('#122437'))
        with QPainter(self.frame) as p:
            surfaces = [self.w]
            if self.w.script_dialog and self.w.script_dialog.isVisible():
                surfaces.append(self.w.script_dialog)
            for dialog in (self.w.inference_ui.dialog,self.w.export_settings_dialog,self.w.export_progress_dialog):
                if dialog and dialog.isVisible() and dialog not in surfaces:
                    surfaces.append(dialog)
            modal = QApplication.activeModalWidget()
            if modal and modal not in surfaces:
                surfaces.append(modal)
            if modal is not self.modal:
                self.modal = modal
                if modal:
                    print('Dialog',modal.windowTitle(),flush=True)
                    if isinstance(modal,QMessageBox) and modal.standardButtons()==QMessageBox.Ok:
                        ok = modal.button(QMessageBox.Ok)
                        self.pointer = self.offset(modal)+ok.mapTo(modal,ok.rect().center())
                        QTimer.singleShot(1200,ok.click)
            for surface in surfaces:
                hidden = check_surface(self.w,surface)
                pos = self.offset(surface)
                if surface is not self.w:
                    p.fillRect(self.w.rect(),QColor(0,0,0,70))
                p.drawPixmap(pos,surface.grab())
                for rect in hidden:
                    p.fillRect(rect.translated(pos),Qt.black)
            p.setPen(Qt.white)
            p.setFont(QFont('Microsoft YaHei',15))
            p.drawText(0,self.w.height(),self.w.width(),54,Qt.AlignCenter,self.caption)
            p.translate(self.pointer)
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(QPen(QColor('#fcac16'),3 if self.down else 1))
            p.setBrush(QColor(255,187,0,105 if self.down else 38))
            p.drawEllipse(QPoint(),14,14)
            p.setPen(QPen(Qt.black,1.4))
            p.setBrush(Qt.white)
            p.drawPolygon(QPolygon([QPoint(x,y) for x,y in [(0,0),(3,19),(7,14),(12,22),(15,20),(11,12),(18,11)]]))
        while self.count < target:
            self.encoder.stdin.write(self.frame.constBits())
            self.count += 1

    def finish(self):
        self.timer.stop()
        self.encoder.stdin.close()
        if self.encoder.wait():
            raise RuntimeError('FFmpeg failed')
        print(self.count,'frames,',self.count/20,'seconds, wall time',round(time.monotonic()-self.start,2))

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
        self.wait(.65)

    def move(self, widget, pt=None):
        dest = self.offset(widget.window())+widget.mapTo(widget.window(),pt or widget.rect().center())
        start = self.pointer
        for i in range(1,13):
            x = i/12
            self.pointer = start+(dest-start)*(x*x*(3-2*x))
            self.wait(.031)

    def control(self, name, verb='click', value=None):
        print(name,flush=True)
        widget = self.api._widget(name)
        if not widget.isVisible():
            self.call('control',name=name,verb='reveal')
            self.wait(.4)
        if isinstance(widget,QTabWidget):
            self.move(widget.tabBar(),widget.tabBar().tabRect(value).center())
        else:
            self.move(widget)
        self.down = True
        self.wait(.15)
        self.call('control',name=name,verb=verb,value=value)
        self.down = False
        self.wait(.55)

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
                self.pointer = canvas.mapTo(self.w,pos)
                QTest.mouseMove(canvas,pos)
                self.wait(.04)
            QTest.mouseRelease(canvas,Qt.LeftButton,pos=pos)
        else:
            self.call('canvas',frame=self.w.current_frame,points=[[x,y]])
        self.down = False
        self.wait(.7)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--video', type=Path)
    source = parser.add_mutually_exclusive_group()
    source.add_argument('--annotation', type=Path)
    source.add_argument('--model', type=Path)
    source.add_argument('--replay', type=Path)
    parser.add_argument('--output',type=Path,required=True)
    args = parser.parse_args()
    if not args.replay and not (args.video and (args.annotation or args.model)):
        parser.error('Use --replay or --video with --model or --annotation.')
    if args.output.exists() or not shutil.which('ffmpeg'):
        parser.error('Install FFmpeg and choose a new MP4 path.')
    args.output.parent.mkdir(exist_ok=True,parents=True)
    with tempfile.TemporaryDirectory() as scratch:
        config.SETTINGS_INI_PATH = Path(scratch)/'settings.ini'
        source = (ROOT/'settings.windows.ini').read_text(encoding='utf-8-sig')
        source = source.replace('render_mode=mpv_gl','render_mode=cpu_frames').replace('language=en','language=zh_CN')
        source = source.replace('=bee\n','=bumblebee\n')
        source = source.replace('recovery_dir=', 'recovery_dir='+Path(scratch,'recovery').as_posix())
        for program in ('ffmpeg','ffprobe'):
            source = source.replace('runtime/bin/'+program+'.exe',Path(shutil.which(program)).as_posix())
        config.SETTINGS_INI_PATH.write_text(source,encoding='utf-8')
        app = QApplication([])
        QFontDatabase.addApplicationFont('C:/Windows/Fonts/msyh.ttc')
        app.setFont(QFont('Microsoft YaHei',9))
        install(app,'zh_CN')
        from ui.window import MainWindow
        w = MainWindow(raster_only=True)
        assert Path(w.settings.fileName()).resolve()==config.SETTINGS_INI_PATH.resolve()
        w.resize(1460,940)
        w.show()
        QTest.qWait(300)
        rec = Recorder(w,args.output)
        try:
            if args.replay:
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
