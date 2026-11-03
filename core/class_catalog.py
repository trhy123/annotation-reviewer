"""Configured annotation classes and ID-table groups; no GUI dependencies."""
import configparser
from pathlib import Path
from app.paths import application_data_root, settings_template_path


def class_settings_path():
    return application_data_root()/'settings.ini'


def validate_classes(items):
    classes = {}
    for key, value in items:
        number, name = int(key), str(value).strip().strip('"').strip()
        if number in classes or number < 0 or not name or name.casefold() == 'multiple' or any(c in name for c in ',;|'):
            raise ValueError('Use distinct nonnegative model IDs and nonempty class names without , ; |.')
        classes[number] = name
    if not classes or len({name.casefold() for name in classes.values()}) != len(classes):
        raise ValueError('Configure distinct annotation classes.')
    return dict(sorted(classes.items()))


def load_class_catalog(path=None, *, fallback=None):
    path = Path(path or class_settings_path())
    fallback = Path(fallback or settings_template_path())
    config = configparser.ConfigParser(interpolation=None)
    config.optionxform = str
    if path.is_file():
        config.read(path, encoding='utf-8-sig')
    defaults = configparser.ConfigParser(interpolation=None)
    defaults.optionxform = str
    if fallback.is_file():
        defaults.read(fallback, encoding='utf-8-sig')
    source = config if config.has_section('classes') else defaults
    if not source.has_section('classes'):
        raise ValueError(f'No [classes] definitions found in {path} or {fallback}.')
    classes = validate_classes(source.items('classes'))
    source = config if config.has_section('id_groups') else defaults if not config.has_section('classes') else config
    names = {name.casefold():name for name in classes.values()}
    groups = []
    used = set()
    if source.has_section('id_groups'):
        for key, value in sorted(source.items('id_groups'), key=lambda item:int(item[0])):
            group = tuple(part.strip() for part in value.strip().strip('"').split(',') if part.strip())
            normalized = {name.casefold() for name in group}
            if not group or len(group) != len(normalized) or not normalized <= names.keys() or normalized & used:
                raise ValueError('Each id_groups row must list configured classes, without repeating a class in another group.')
            used.update(normalized)
            bucket = group[0].casefold() if len(group) == 1 and group[0].casefold() != 'other' else 'group_'+str(int(key))
            groups.append((bucket, tuple(names[name.casefold()] for name in group)))
    else:
        groups = [('group_'+str(number),(name,)) for number,name in classes.items()]
    return classes, tuple(groups)
