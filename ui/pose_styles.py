"""Named keypoint styles use the same symbols and validation as coordinate markers."""
from urllib.parse import quote

from PySide6.QtCore import QSettings

from app.config import platform_settings_template_path
from core.markers import clean_marker_style
from rendering.pose_overlay import default_style


def _prefix(name):
    # An arbitrary model node name can include slashes, including a literal "%2F".
    return 'pose_styles/'+quote(name,safe='')+'/'


def write_style(settings, name, style):
    value = clean_marker_style('coordinate',style)
    prefix = _prefix(name)
    for key, item in value.items():
        settings.setValue(prefix+key,item)
    return value


def point_style(settings, name):
    prefix = _prefix(name)
    template = QSettings(str(platform_settings_template_path()),QSettings.IniFormat)
    defaults = default_style(name)
    defaults = {k:template.value(prefix+k,v) for k,v in defaults.items()}
    values = {k:settings.value(prefix+k,v) for k,v in defaults.items()}
    try:
        style = clean_marker_style('coordinate',values)
    except ValueError:
        return clean_marker_style('coordinate',defaults)
    if any(not settings.contains(prefix+k) for k in defaults):
        write_style(settings,name,style)
    return style


def direction_style(settings, value=None):
    prefix = 'pose_display/direction/'
    defaults = dict(start='none', end='arrow', size=11., outline=1., fill='#ffdc45', border='#32240c')
    if value is not None:
        style = clean_marker_style('direction', value)
        for key, v in style.items():
            settings.setValue(prefix+key, v)
        return style
    try:
        return clean_marker_style('direction', {k:settings.value(prefix+k, v) for k,v in defaults.items()})
    except ValueError:
        return defaults
