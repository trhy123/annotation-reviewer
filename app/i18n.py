"""One Qt translation boundary; English source text and external UTF-8 catalogues."""
import json
from pathlib import Path
from PySide6.QtCore import QCoreApplication, QSettings, QTranslator, QLibraryInfo
from app.paths import bundled_resources_root


def tr(source, *values, context='Reviewer', **named):
    text=QCoreApplication.translate(context,str(source))
    return text.format(*values,**named) if values or named else text


class Catalogue(QTranslator):
    def __init__(self, path, parent=None):
        super().__init__(parent)
        self.messages=json.loads(Path(path).read_text(encoding='utf-8-sig'))

    def translate(self, context, sourceText, disambiguation=None, n=-1):
        return self.messages.get(context+'\x04'+sourceText,self.messages.get(sourceText))

    def isEmpty(self):
        return not self.messages


def install(app, language=None):
    from app.config import SETTINGS_INI_PATH
    if language is None:
        language=str(QSettings(str(SETTINGS_INI_PATH),QSettings.Format.IniFormat).value('ui/language','en'))
    for translator in getattr(app,'_reviewer_translators',[]):app.removeTranslator(translator)
    app._reviewer_translators=[]
    app._reviewer_language='zh_CN' if language=='zh_CN' else 'en'
    if language=='zh_CN':
        qt=QTranslator(app)
        if qt.load('qtbase_zh_CN',QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)):
            app.installTranslator(qt);app._reviewer_translators.append(qt)
        resources=bundled_resources_root()
        path=next((p for p in (resources/'translations/zh_CN.json',resources/'_internal/translations/zh_CN.json') if p.is_file()),None)
        if path is not None:
            translator=Catalogue(path,app)
            app.installTranslator(translator);app._reviewer_translators.append(translator)
