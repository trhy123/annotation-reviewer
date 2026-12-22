"""Named keypoint styles use the same symbols and validation as coordinate markers."""
from urllib.parse import quote
from zlib import crc32

from PySide6.QtCore import QSettings
from PySide6.QtGui import QColor

from app.config import platform_settings_template_path
from core.markers import clean_marker_style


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
    color = QColor.fromHsv(crc32(name.encode('utf8'))%360,190,255)
    defaults = dict(symbol='●',fill=color.name(),size=8,border='#15191F',outline=1)
    defaults = {k:template.value(prefix+k,v) for k,v in defaults.items()}
    values = {k:settings.value(prefix+k,v) for k,v in defaults.items()}
    try:
        style = clean_marker_style('coordinate',values)
    except ValueError:
        return clean_marker_style('coordinate',defaults)
    if any(not settings.contains(prefix+k) for k in defaults):
        write_style(settings,name,style)
    return style
