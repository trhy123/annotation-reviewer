"""Anchors and markup for annotation text, in display pixels."""
from functools import lru_cache
import re


TEXT_ANCHORS = {
    'above_left': ('Above · Left', 0., 0., False),
    'above_center': ('Above · Center', .5, 0., False),
    'above_right': ('Above · Right', 1., 0., False),
    'inside_top_left': ('Inside top · Left', 0., 0., True),
    'inside_top_center': ('Inside top · Center', .5, 0., True),
    'inside_top_right': ('Inside top · Right', 1., 0., True),
    'center_left': ('Center · Left', 0., .5, None),
    'center_center': ('Center · Center', .5, .5, None),
    'center_right': ('Center · Right', 1., .5, None),
    'inside_bottom_left': ('Inside bottom · Left', 0., 1., False),
    'inside_bottom_center': ('Inside bottom · Center', .5, 1., False),
    'inside_bottom_right': ('Inside bottom · Right', 1., 1., False),
    'below_left': ('Below · Left', 0., 1., True),
    'below_center': ('Below · Center', .5, 1., True),
    'below_right': ('Below · Right', 1., 1., True),
}
TEXT_PLACEMENTS = {
    'id': ('below_left', 5, -3),
    'label': ('inside_bottom_left', 5, -3),
    'confidence': ('above_left', 0, 0),
}
_LABEL_MARKUP = re.compile(r'(\*{1,3})([^*]+)\1')


@lru_cache(maxsize=512)
def label_lines(label, weight):
    lines = []
    for line in label.replace(r'\n', '\n').split('\n'):
        runs = []
        end = 0
        for match in _LABEL_MARKUP.finditer(line):
            if match.start() > end:
                runs.append((line[end:match.start()], weight, False))
            marker, text = match.groups()
            runs.append((text, max(weight, 700) if len(marker) >= 2 else weight,
                         len(marker) in (1, 3)))
            end = match.end()
        if end < len(line):
            runs.append((line[end:], weight, False))
        lines.append(tuple(runs))
    return tuple(lines)
