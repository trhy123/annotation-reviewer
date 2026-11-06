"""One Qt translation boundary; English source text and external UTF-8 catalogues."""
import json
import weakref
from pathlib import Path
from PySide6.QtCore import QCoreApplication, QSettings, QTranslator, QLibraryInfo, QObject
from app.paths import bundled_resources_root


class TranslatedText(str):
    """A normal display string that retains its translation recipe."""
    def __new__(cls, render):
        value = super().__new__(cls, render())
        value.render = render
        return value

    def __add__(self, other):
        return TranslatedText(lambda: self.render()+display_text(other))

    def __radd__(self, other):
        return TranslatedText(lambda: display_text(other)+self.render())

    def format(self, *values, **named):
        return TranslatedText(lambda: self.render().format(
            *(display_text(v) if isinstance(v, TranslatedText) else v for v in values),
            **{k:display_text(v) if isinstance(v, TranslatedText) else v for k,v in named.items()}))

    def __copy__(self):
        return self

    def __deepcopy__(self, memo):
        return str(self)

    def __reduce__(self):
        return str, (str(self),)


def display_text(value):
    return value.render() if isinstance(value, TranslatedText) else value


def tr(source, *values, context='Reviewer', **named):
    if isinstance(source, TranslatedText):
        text = TranslatedText(source.render)
    else:
        source = str(source)
        text = TranslatedText(lambda: QCoreApplication.translate(context,source))
    return text.format(*values,**named) if values or named else text


def join_text(separator, values):
    values = tuple(values)
    return TranslatedText(lambda: separator.join(str(display_text(value)) for value in values))


_bindings = {}
_refreshing = False


def bind_text(owner, key, value, setter='setText', getter='text'):
    """Bind UI text only; plain strings are user content and remove an old binding."""
    if _refreshing or not isinstance(owner, QObject):
        return
    identity = id(owner)
    record = _bindings.get(identity)
    if not isinstance(value, TranslatedText):
        if record is not None:
            record[1].pop(key, None)
        return
    if record is None:
        reference = weakref.ref(owner, lambda _ref, identity=identity: _bindings.pop(identity, None))
        record = (reference, {})
        _bindings[identity] = record
    read = (lambda obj: getattr(obj,getter)()) if isinstance(getter,str) else getter
    apply = (lambda obj,text: getattr(obj,setter)(text)) if isinstance(setter,str) else setter
    record[1][key] = (value, apply, read, read(owner) if read else None)


def bind_item_text(item, key, value, setter='setText', getter='text'):
    """Resolve table items through their living table; Qt owns and replaces items."""
    if isinstance(item, QObject):
        return bind_text(item,key,value,setter,getter)
    table = item.tableWidget() if hasattr(item,'tableWidget') else None
    if table is None:
        return
    if not isinstance(value, TranslatedText) and id(table) not in _bindings:
        return
    location = ('item',item.row(),item.column()) if item.row() >= 0 else None
    if location is None:
        for column in range(table.columnCount()):
            if table.horizontalHeaderItem(column) is item:
                location = ('horizontalHeaderItem',column)
                break
    if location is None:
        for row in range(table.rowCount()):
            if table.verticalHeaderItem(row) is item:
                location = ('verticalHeaderItem',row)
                break
    if location is None:
        return
    method, *indices = location
    def read(owner):
        current = getattr(owner,method)(*indices)
        return getattr(current,getter)() if current is not None else None
    def apply(owner, text):
        current = getattr(owner,method)(*indices)
        if current is not None:
            getattr(current,setter)(text)
    bind_text(table,(key,*location),value,apply,read)


def bound_text(owner, key, default=''):
    record = _bindings.get(id(owner))
    binding = record[1].get(key) if record else None
    return binding[0] if binding else default


def refresh_translations(app):
    from shiboken6 import isValid
    global _refreshing
    _refreshing = True
    try:
        for identity, (reference, fields) in list(_bindings.items()):
            owner = reference()
            if owner is None or not isValid(owner):
                _bindings.pop(identity, None)
                continue
            for key, (value, apply, read, expected) in list(fields.items()):
                if read and read(owner) != expected:
                    fields.pop(key, None)
                    continue
                blocked = owner.blockSignals(True)
                try:
                    apply(owner, value.render())
                    fields[key] = (value, apply, read, read(owner) if read else None)
                finally:
                    owner.blockSignals(blocked)
        if hasattr(app, 'allWidgets'):
            for widget in app.allWidgets():
                if hasattr(widget, '_sync_content_tooltip'):
                    widget._sync_content_tooltip(widget.currentText() if hasattr(widget,'currentText') else widget.text())
                widget.updateGeometry()
                widget.update()
    finally:
        _refreshing = False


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
    for translator in getattr(app,'_reviewer_translators',[]):
        app.removeTranslator(translator)
        translator.deleteLater()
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
    refresh_translations(app)
