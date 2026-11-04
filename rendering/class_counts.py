"""Class counts shared by preview and export HUDs."""
from collections import Counter


def count_classes(items):
    return dict(Counter(name for item in items
                        if (name := str(item.get('class') or '').strip().casefold())))


def details_class_counts(details):
    counts = details.get('class_counts')
    return counts if counts is not None else count_classes(details.get('data', ()))


def format_class_counts(counts, style=None):
    classes = style.get('classes', counts) if isinstance(style, dict) else counts
    return '    '.join(f'{name}: {counts.get(str(name).strip().casefold(), 0)}'
                       for name in classes)
