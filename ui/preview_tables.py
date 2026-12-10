"""Read-only table projections of the layer currently displayed by the lab."""
from app.i18n import tr
import pandas as pd
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor


def source(lab):
    return lab.source.signature()


def track_rows(lab, track):
    identity = tuple(track) if isinstance(track, (tuple, list)) else lab.focus_key
    rows = lab.source.track_rows(identity)
    result = pd.DataFrame(rows) if rows else pd.DataFrame(columns=['frame', 'track_id', 'x', 'y'])
    return result


def focus_track(lab, track, frame=None):
    rows = track_rows(lab, track)
    if rows.empty:
        return
    frame = lab.main.current_frame if frame is None else frame
    row = rows.loc[(rows.frame-frame).abs().idxmin()].to_dict()
    lab.focus(row)
    lab.main.sync_video_to_frame(int(row['frame']), update_panels=True)


def update_ids(window, lab):
    key = (source(lab), frozenset(lab.selected_keys))
    if getattr(window, '_preview_ids_key', None) == key:
        return
    columns = ['Source', 'Run', 'class', 'ID(track_id)', 'x', 'y', 'frame', 'Frames']
    buckets = {name: [] for name in window.ids_tables}
    for item in lab.source.summaries():
        cls = ', '.join(sorted(item['classes']))
        buckets[window.ids_class_bucket(cls)].append({'_track_id': item['track'], '_preview_key': item['key'],
            'Source': item['Source'], 'Run': item['Run'], 'class': cls, 'ID(track_id)': str(item['track']),
            'frame': f"{item['start']}–{item['end']}", 'Frames': item['count'],
            **{axis: window.coordinate_range_text([item.get(axis+'_min'), item.get(axis+'_max')]) for axis in ('x', 'y')}})
    window._table_updating = True
    try:
        for bucket, table in window.ids_tables.items():
            window.populate_ids_section(table, buckets[bucket], columns)
            for i, row in enumerate(buckets[bucket]):
                table.item(i, 0).setData(Qt.ItemDataRole.UserRole + 8, row['_preview_key'])
            style_rows(table, buckets[bucket])
            window.select_table_rows(table, [i for i, row in enumerate(buckets[bucket]) if row['_preview_key'] in lab.selected_keys])
        window.ids_other_group.setVisible(bool(buckets['other']))
        window.sync_ids_row_header_widths()
    finally:
        window._table_updating = False
    window._preview_ids_key = key
    window._ids_table_refresh_key = None


def update_track(window, lab):
    rows = track_rows(lab, lab.focused_id())
    rows = rows.drop(columns=[c for c in rows.columns if c.lower() in ('video', 'video_path', 'video_name')])
    key = (source(lab), lab.focus_key)
    if getattr(window, '_preview_track_key', None) != key:
        window.track_table.clearSpans()
        window.populate_table(window.track_table, rows, selected_by_track=False)
        style_rows(window.track_table, rows.to_dict('records'))
        for i, frame in enumerate(rows.frame):
            item = window.track_table.item(i, 0)
            if item is not None:
                item.setData(Qt.ItemDataRole.UserRole + 2, int(frame))
        window._preview_track_key = key
    window.track_current_id_label.setText(tr('ID: {v0} ({v1})', v0=(lab.focused_id() if lab.focused_id() is not None else "-"), v1=("Raw" if lab.focus_key and lab.focus_key[0] != "post" else "Preview")))
    window.select_table_rows(window.track_table, [i for i, frame in enumerate(rows.frame) if frame == window.current_frame])
    window._track_table_refresh_key = None


def style_rows(table, rows):
    for i, row in enumerate(rows):
        color = QColor(35, 105, 175) if row.get('Source') == 'Raw' else QColor(25, 125, 65)
        for col in range(table.columnCount()):
            header = table.horizontalHeaderItem(col)
            item = table.item(i, col)
            if item is not None and header is not None and header.text() in ('Source', 'track_id', 'ID(track_id)'):
                item.setForeground(color)
            if item is not None and header is not None and header.text() in ('track_id', 'ID(track_id)', 'raw_track_id'):
                font = item.font()
                font.setItalic(row.get('Source') == 'Raw' or header.text() == 'raw_track_id')
                item.setFont(font)


def trails(window, lab, frame, identity=None):
    if identity is None:
        return [trail for key in lab.selected_keys for trail in trails(window,lab,frame,key)]
    rows = track_rows(lab, identity)
    result = []
    for mode in ('before', 'after'):
        if not getattr(window, 'trail_'+mode+'_check').isChecked():
            continue
        subset = rows
        if not getattr(window, mode+'_trail_simple_check').isChecked():
            limit = window.trail_frame_limit(mode)
            subset = subset[subset.frame <= frame] if mode == 'before' else subset[subset.frame >= frame]
            if limit is not None:
                subset = subset[(subset.frame-frame).abs() <= limit]
        ranges = window.trail_allowed_frame_ranges(mode)
        if ranges:
            subset = subset[subset.frame.map(lambda f: any(a <= f <= b for a, b in ranges))]
        points = subset[['frame', 'x', 'y']].dropna().drop_duplicates('frame').to_numpy().tolist()
        for group in window.contiguous_trail_groups(window.reference_trail_points(points), max_gap_frames=1):
            if len(group) < 2:
                continue
            track = int(rows.iloc[0]['track_id'])
            result.append(dict(track_id=("preview", identity), trail_mode=mode,
                point_frames=[f for f, _, _ in group], current_frame=frame,
                points=[(x, y) for _, x, y in group],
                color=window.trail_endpoint_rgbs(window.id_rgb(track), mode)[0],
                alpha=getattr(window, mode+'_start_alpha_spin').value(),
                thickness=getattr(window, mode+'_start_width_spin').value(),
                style=window.display_control_text(getattr(window, mode+'_style_edit')).strip().lower()))
    return window.trails_in_current_frame(result, frame)
