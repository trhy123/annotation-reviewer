"""Localized, accessible review messages; raw diagnostic codes stay in reports."""
from __future__ import annotations

from html import escape
import re

from app.i18n import TranslatedText, display_text, tr


def geometry_issue_text(code):
    code = str(code)
    if match := re.fullmatch(r'unregistered_frame_(\d+)', code):
        return tr('The proposed Camera revision cannot register frame {frame}. This is a Camera support issue, not a ruler-length conflict.', frame=match[1])
    if match := re.fullmatch(r'missing_observation_(.+)_(\d+)', code):
        return tr('{ruler} point {point}: source observation is missing.', ruler=match[1], point=match[2])
    return tr(code)


def diagnostic_html(entries):
    """Retain translation recipes, escape user IDs, and pair color with words."""
    entries = tuple(entries)

    def render():
        paragraphs = []
        for entry in entries:
            text = entry.get('text', '') if isinstance(entry, dict) else entry
            severity = entry.get('severity', '') if isinstance(entry, dict) else ''
            color = {'error': '#ef5350', 'warning': '#e8a137'}.get(severity)
            prefix = tr('Conflict') if severity == 'error' else tr('Review') if severity == 'warning' else ''
            label = (str(display_text(prefix)) + ' · ') if prefix else ''
            style = f'color:{color};font-weight:600;' if color else ''
            paragraphs.append('<p style="margin:3px 0;' + style + '">' +
                              escape(label + str(display_text(text))) + '</p>')
        return ''.join(paragraphs)

    return TranslatedText(render)
