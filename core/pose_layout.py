"""Pure keypoint layout rules shared by the canvas, video export and analysis."""
from functools import lru_cache
import json
from urllib.parse import quote


def labels(pose, profiles, field='labels'):
    names = list(pose['nodes'])
    profile = profiles.get(json.dumps(names, ensure_ascii=False, separators=(",", ":"))) if profiles else None
    return dict(zip(names, profile[field] if profile else names))


def default_links(pose, profiles):
    roles = {role:name for name, role in labels(pose, profiles, 'roles').items()}
    axis = [roles['thorax'], roles['head']] if {'thorax','head'} <= roles.keys() else []
    edges = pose.get('edges') or [[roles[a], roles[b]] for a,b in [('head','thorax'), ('thorax','abdomen')]
                              if a in roles and b in roles]
    return edges, axis


@lru_cache(maxsize=128)
def _layout_key(names, roles):
    # Identical numeric keys can represent different body parts.
    layout = names if names == roles else (names, roles)
    return 'pose_display/links/' + quote(json.dumps(layout, ensure_ascii=False), safe='')


def layout_key(pose, profiles):
    return _layout_key(tuple(pose['nodes']), tuple(labels(pose, profiles, 'roles').values()))


def read_links(key, value):
    from urllib.parse import unquote
    try:
        layout = json.loads(unquote(key.rsplit('/', 1)[1]))
        names = layout[0] if isinstance(layout[0], list) else layout
        decoded = json.loads(value)
        edges, arrow = decoded['edges'], decoded['arrow']
        if isinstance(edges, list) and isinstance(arrow, list) and all(
                isinstance(pair, list) and len(pair) == 2 and pair[0] != pair[1] and
                all(name in names for name in pair) for pair in edges + ([arrow] if arrow else [])):
            return edges, arrow
    except (ValueError, KeyError, IndexError, TypeError):
        pass
    return None
