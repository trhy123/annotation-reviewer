"""One Qt translation boundary; English source text and external UTF-8 catalogues."""
import json
import weakref
from codecs import BOM_UTF8
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from string import Formatter
from PySide6.QtCore import QCoreApplication, QIODevice, QSaveFile, QSettings, QTranslator, QLibraryInfo, QLocale, QObject
from app.config_issues import json_files, report
from app.paths import application_data_root, bundled_binary_root, macos_bundle


LANGUAGE_LIST = 'languages.json'
VALIDATION_VERSION = 1
_RESERVED_LANGUAGE_CODES = {'en', Path(LANGUAGE_LIST).stem}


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


def live_widgets(app):
    from PySide6.QtWidgets import QWidget
    from shiboken6 import isValid

    for widget in app.allWidgets():
        if isinstance(widget, QWidget) and isValid(widget) and not getattr(widget.window(), '_closing', False):
            yield widget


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
            for widget in live_widgets(app):
                if hasattr(widget, '_sync_content_tooltip'):
                    widget._sync_content_tooltip(widget.currentText() if hasattr(widget,'currentText') else widget.text())
                widget.updateGeometry()
                widget.update()
    finally:
        _refreshing = False


def catalogue_directory():
    bundle = macos_bundle()
    return (application_data_root() if bundle is not None else bundled_binary_root()) / 'translations'


def catalogue_directories():
    bundle = macos_bundle()
    roots = (catalogue_directory(),) if bundle is None else (catalogue_directory(), bundle.parent / 'translations')
    return tuple(dict.fromkeys(roots))


def is_catalogue_code(code):
    return bool(code and not code.startswith('._') and code not in {'.', '..'} and code.casefold() not in _RESERVED_LANGUAGE_CODES
                and not any(char in code for char in '/\\:'))


def catalogue_path(language):
    if not is_catalogue_code(language):
        return None
    for directory in catalogue_directories():
        path = directory / f'{language}.json'
        if path.is_file() and not path.is_symlink():
            return path
    return None


def catalogue_paths():
    paths = {}
    for directory in catalogue_directories():
        for path in json_files(directory):
            if is_catalogue_code(path.stem):
                paths.setdefault(path.stem, path)
    return paths


def parse_catalogue(data):
    try:
        content = json.loads(data.decode('utf-8-sig'))
    except (ValueError, RecursionError):
        return None
    if not isinstance(content, list) or len(content) != 2 or not all(isinstance(part, dict) for part in content):
        return None
    description, messages = content

    def format_fields(text):
        return sorted((name, spec, conversion or '') for _, name, spec, conversion in Formatter().parse(text)
                      if name is not None)

    valid = {}
    for source, translated in messages.items():
        if isinstance(translated, str) and translated.strip():
            try:
                if format_fields(source.split('\x04', 1)[-1]) == format_fields(translated):
                    valid[source] = translated
            except ValueError:
                continue
    if not valid:
        return None
    name = description.get('name')
    return (name.strip() if isinstance(name, str) else '', valid)


def _file_revision(path):
    stat = path.stat()
    return stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, stat.st_ino


@lru_cache(maxsize=16)
def _catalogue_source(path, revision):
    data = path.read_bytes()
    text_bytes = data.removeprefix(BOM_UTF8).replace(b'\r\n', b'\n')
    return data, sha256(text_bytes).hexdigest()


@lru_cache(maxsize=16)
def _read_catalogue(path, revision):
    raw = _catalogue_source(path, revision)[0]
    result = parse_catalogue(raw)
    if result is None:
        try:
            json.loads(raw.decode("utf-8-sig"))
            raise ValueError("Unusable translation catalogue")
        except (ValueError, RecursionError) as exc:
            report(path, exc)
    return result


def read_catalogue(path):
    path = Path(path)
    try:
        return _read_catalogue(path, _file_revision(path))
    except OSError as exc:
        report(path, exc)
        return None


def language_label(code, name=''):
    if name:
        return name
    if code == 'en':
        return 'English'
    name = QLocale(code).nativeLanguageName()
    return f'{name} ({code})' if name else code


def write_language_file(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    output = QSaveFile(str(path))
    if not output.open(QIODevice.OpenModeFlag.WriteOnly) or output.write(data) != len(data) or not output.commit():
        raise OSError(output.errorString())


def _read_language_list(path):
    try:
        content = json.loads(path.read_text(encoding='utf-8-sig'))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError) as exc:
        report(path, exc)
        return None
    if not isinstance(content, dict):
        report(path, ValueError("Expected a language index object"))
        return None
    return content


def available_languages():
    paths = catalogue_paths()
    list_path = catalogue_directory() / LANGUAGE_LIST
    saved = _read_language_list(list_path)
    preferences = saved or {}
    stored_order = preferences.get('order')
    order = list(dict.fromkeys(code for code in stored_order if isinstance(code, str))) if isinstance(stored_order, list) else []
    if 'en' not in order:
        order.insert(0, 'en')
    order.extend(sorted(paths.keys() - set(order), key=lambda code: (code.casefold(), code)))
    stored_validation = preferences.get('validation') if preferences.get('validation_version') == VALIDATION_VERSION else None
    if not isinstance(stored_validation, dict):
        stored_validation = {}

    languages = []
    validation = {}
    for code in order:
        if code == 'en':
            languages.append((code, language_label(code)))
            continue
        path = paths.get(code)
        if path is None:
            continue
        try:
            revision = _file_revision(path)
            _, digest = _catalogue_source(path, revision)
            entry = stored_validation.get(code)
            if (not isinstance(entry, dict) or entry.get('sha256') != digest
                    or not isinstance(entry.get('valid'), bool) or not isinstance(entry.get('name'), str)):
                catalogue = _read_catalogue(path, revision)
                entry = {'sha256': digest, 'valid': catalogue is not None, 'name': catalogue[0] if catalogue else ''}
        except OSError as exc:
            report(path, exc)
            continue
        validation[code] = entry
        if entry['valid']:
            languages.append((code, language_label(code, entry['name'])))

    updated = {**preferences, 'order': order, 'validation_version': VALIDATION_VERSION, 'validation': validation}
    if saved is not None and updated != saved:
        try:
            if _read_language_list(list_path) == saved:
                write_language_file(list_path, (json.dumps(updated, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))
        except OSError:
            pass  # Read-only installations can still list and select languages.
    return languages


class Catalogue(QTranslator):
    def __init__(self, messages, parent=None):
        super().__init__(parent)
        self.messages = messages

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
    app._reviewer_language = 'en'
    app._reviewer_language_label = language_label('en')
    app._reviewer_language_error = ''
    path = catalogue_path(language) if language.casefold() != 'en' else None
    catalogue = read_catalogue(path) if path is not None else None
    if catalogue is not None:
        name, messages = catalogue
        app._reviewer_language = language
        app._reviewer_language_label = language_label(language, name)
        qt=QTranslator(app)
        if qt.load(QLocale(language), 'qtbase', '_', QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)):
            app.installTranslator(qt);app._reviewer_translators.append(qt)
        translator=Catalogue(messages,app)
        app.installTranslator(translator);app._reviewer_translators.append(translator)
    elif language.casefold() != 'en':
        app._reviewer_language_error = tr('Could not load language {v0}. Using English.', v0=language)
    refresh_translations(app)
