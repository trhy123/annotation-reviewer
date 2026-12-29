"""Reveal local files without launching them."""
import html
from pathlib import Path
import subprocess
import sys

from PySide6.QtCore import QUrl, Qt
from PySide6.QtGui import QDesktopServices

from app.i18n import tr
from ui.widgets import QLabel, QLineEdit


def reveal(path):
    path = Path(path).absolute()
    if not path.exists():
        return
    if sys.platform == 'win32' and path.is_file():
        subprocess.Popen(['explorer.exe', '/select,', str(path)])
    elif sys.platform == 'darwin':
        subprocess.Popen(['open', '-R', str(path)])
    else:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path if path.is_dir() else path.parent)))


class FilePath(QLineEdit):
    """Keep text selection and editing. Read-only paths work with a plain click."""
    def __init__(self, *args):
        super().__init__(*args)
        self.setToolTip(tr('Click a read-only path or Ctrl+click an editable path to locate the file.'))
        self._press = None

    def mousePressEvent(self, event):
        self._press = event.position()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        if (event.button()==Qt.LeftButton and self._press is not None
                and (event.position()-self._press).manhattanLength()<4
                and (self.isReadOnly() or event.modifiers() & Qt.ControlModifier)
                and self.text().strip()):
            reveal(self.text().strip())
        self._press = None


class FileReceipt(QLabel):
    def __init__(self, *args):
        super().__init__(*args)
        self.files = {}
        self.linkActivated.connect(lambda key: reveal(self.files[key]) if key in self.files else None)

    def setText(self, text):
        self.setTextFormat(Qt.PlainText)
        super().setText(text)

    def show_paths(self, text, *paths):
        self.files = {str(i):str(p) for i,p in enumerate(paths)}
        body = html.escape(text).replace('\n','<br>')
        for key,path in self.files.items():
            value = html.escape(path)
            body = body.replace(value, f'<a href="{key}">{value}</a>', 1)
        self.setTextInteractionFlags(Qt.TextBrowserInteraction)
        self.setTextFormat(Qt.RichText)
        super().setText(body)
