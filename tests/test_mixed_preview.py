import json
import os
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from inference.raw_inference_cache import RawCacheWriter
from inference.preview_source import PreviewSource
from ui.postprocess_lab import ResultReader


class MixedSourceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.raw = self.root / 'raw.sqlite'
        writer = RawCacheWriter(self.raw, {'total_frames': 20, 'class_names': {'0': 'bee'}})
        for frame in range(1, 21):
            writer.add_frame(frame, {'xywh': [[frame, 10, 4, 6]], 'cls': [0], 'conf': [.9], 'id': [7]})
        writer.finish()
        writer.close()
        self.lab = SimpleNamespace(inference=SimpleNamespace(raw_cache=self.raw), last=20, view='Mixed',
            metadata={'class_names': {'0': 'bee'}}, selected_reader=lambda: None)
        self.source = PreviewSource(self.lab)

    def result(self, number, start, end, empty=()):
        path = self.root / f'{number}.sqlite'
        with sqlite3.connect(path) as db:
            db.executescript('CREATE TABLE preview_rows(frame,track_id,det_index,data); CREATE TABLE postprocess_events(frame,track_id,det_index,data);')
            for frame in range(start, end+1):
                if frame not in empty:
                    db.execute('INSERT INTO preview_rows VALUES (?,?,?,?)', (frame, 7, 0, json.dumps(dict(
                        x=frame+100*number, y=10, w=4, h=6, detected=1, raw_track_id=7, **{'class': 'bee'}))))
        db.close()
        return ResultReader(dict(request_id=number, result_path=str(path), start=start, end=end, mode='local',
            video=str(self.root/'video.mp4'), config_hash=f'config{number}', config={}))

    def test_partition_empty_frame_and_latest_overlap(self):
        a, b = self.result(1, 4, 8, (6,)), self.result(2, 7, 10)
        self.source.install(a)
        self.assertEqual(self.source.rows(6), [])
        self.source.install(b)
        self.assertEqual([(a,b) for a,b,_ in self.source.segments()], [(1,3),(4,6),(7,10),(11,20)])
        self.assertEqual(self.source.rows(6), [])
        self.assertEqual(self.source.rows(7)[0]['x'], 207)
        self.assertEqual(self.source.rows(11)[0]['Source'], 'Raw')
        identities = [self.source.rows(f)[0]['_preview_key'] for f in (1,4,7)]
        self.assertEqual(len(set(identities)), 3)
        self.assertEqual([r['frame'] for r in self.source.track_rows(identities[1])], [4,5])
        summary = self.source.summaries()
        self.assertEqual(sum(item['count'] for item in summary), 19)
        ranges = {item['Run']:(item['x_min'],item['x_max'],item['y_min'],item['y_max']) for item in summary}
        self.assertEqual(ranges, {'':(1,20,10,10),'1':(104,105,10,10),'2':(207,210,10,10)})
        with patch.object(self.source, 'query', side_effect=AssertionError('summary must be cached')):
            self.assertEqual(self.source.summaries(), summary)

    def test_raw_and_trial_are_separate_projections(self):
        result = self.result(1, 4, 8)
        self.source.install(result)
        self.lab.view = 'Raw'
        self.assertEqual(self.source.rows(4)[0]['Source'], 'Raw')
        self.lab.view = 'T0'
        self.lab.selected_reader = lambda: result
        self.assertEqual(self.source.rows(3), [])
        self.assertEqual(self.source.rows(4)[0]['Run'], '1')
        self.lab.view = 'Mixed'
        self.assertEqual(self.source.rows(3)[0]['Source'], 'Raw')

    def test_untracked_boxes_have_frame_local_identity(self):
        with sqlite3.connect(self.raw) as db:
            db.execute('UPDATE raw_detections SET raw_track_id=NULL WHERE frame IN (1,2)')
        db.close()
        one, two = self.source.rows(1)[0], self.source.rows(2)[0]
        self.assertNotEqual(one['_preview_key'], two['_preview_key'])
        self.assertEqual([r['frame'] for r in self.source.track_rows(one['_preview_key'])], [1])

    def test_disjoint_results_remain_loaded(self):
        self.source.install(self.result(1, 2, 4))
        self.source.install(self.result(2, 12, 15))
        self.assertEqual([p[:2] for p in self.source.parts], [(2,4),(12,15)])
        self.assertEqual(self.source.rows(8)[0]['Source'], 'Raw')


class MixedWindowTests(unittest.TestCase):
    def test_range_edits_wait_for_center_and_window_is_independent(self):
        from ui.inference_dialogs import InferenceSettingsDialog
        dialog = InferenceSettingsDialog(self.window.inference_ui)
        self.addCleanup(dialog.close)
        self.assertIsNone(dialog.parentWidget())
        self.assertEqual((dialog.width(), dialog.height()), (840, 810))
        old_range = self.lab.start, self.lab.end
        with patch.object(self.lab, 'update') as changed:
            dialog.before_spin.setValue(17)
            dialog.after_spin.setValue(9)
            changed.assert_not_called()
            self.assertEqual((self.lab.start, self.lab.end), old_range)
            dialog.center_here()
            changed.assert_called_once_with('local')
        self.assertEqual(self.lab.before_seconds, 17)
        self.assertEqual(self.lab.after_seconds, 9)
        self.assertEqual(len(self.lab.source.parts), 2)

    def test_preview_trails_reach_cpu_and_gl_without_crossing_empty_frames(self):
        import numpy as np
        from rendering.overlay_data_store import OverlayStyle
        window, lab = self.window, self.lab
        window.trail_before_check.setChecked(True)
        window.before_trail_simple_check.setChecked(True)
        lab.focus(lab.source.rows(8)[0])
        with patch.object(window, 'opengl_overlay_requested', return_value=False), patch.object(
                window, 'preview_rasterize_trails', side_effect=lambda frame, trails: (frame, False)):
            window.show_frame(8, frame_override=np.zeros((480,640,3), dtype=np.uint8))
        self.assertTrue(window.canvas.overlay_trails)
        packet = window.build_overlay_packet(8, generation=77, style=OverlayStyle(),
            trails=None, trail_config=None, manual_points=[], dynamic_items=[],
            use_snapshot=False, selected_uids=set())
        def check_trails(frame):
            segments = [segment for batch in frame.ribbon_batches for segment in batch.segments]
            self.assertTrue(segments)
            for segment in segments:
                self.assertLessEqual(abs(float(segment[2])-float(segment[0])), 1.01)

        check_trails(packet)
        window.overlay_packet_prefetch_frames_spin.setValue(2)
        with patch.object(window.overlay_scheduler, 'prefetch') as prefetch:
            window.request_overlay_packet_prefetch(7, generation=777, style=OverlayStyle())
        factory = prefetch.call_args.args[1]
        prefetched = factory(8, 777)()
        check_trails(prefetched)
        lab.select_view('Raw')
        lab.focus(lab.source.rows(8)[0])
        packet = window.build_overlay_packet(8, generation=78, style=OverlayStyle(),
            trails=None, trail_config=None, manual_points=[], dynamic_items=[],
            use_snapshot=False, selected_uids=set())
        check_trails(packet)

    def test_raw_font_in_packets_tables_and_cpu_modes(self):
        import numpy as np
        from core.reviewer_core import display_track_id
        from PySide6.QtGui import QImage, QPainter
        from rendering.overlay_data_store import records_to_arrays, build_auto_text_instances, OverlayStyle
        window, lab = self.window, self.lab
        lab.select_view('Raw')
        row = lab.source.rows(5)[0]
        arrays = records_to_arrays([row])
        text = build_auto_text_instances(np.array([[0,0,4,6]]), arrays['track_ids'], arrays['confidences'],
                                        arrays['flags'], np.array([[0,255,0,255]]), OverlayStyle())
        self.assertTrue(text[0].italic)
        lab.focus(row)
        window.update_track_table()
        headers = [window.track_table.horizontalHeaderItem(i).text() for i in range(window.track_table.columnCount())]
        self.assertNotIn('Video', headers)
        for name in ('track_id', 'raw_track_id'):
            if name in headers:
                self.assertTrue(window.track_table.item(0, headers.index(name)).font().italic())
        with patch.object(window, 'opengl_overlay_requested', return_value=False):
            window.show_frame(5, frame_override=np.zeros((480,640,3), dtype=np.uint8))
        image = QImage(640,480,QImage.Format.Format_ARGB32)
        painter = QPainter(image)
        try:
            for mode in ('box', 'point', 'none'):
                for raster in (False, True):
                    window.canvas.overlay_marker_mode = mode
                    window.canvas.overlay_geometry_rasterized = raster
                    with patch.object(window.canvas, 'draw_outlined_text') as draw:
                        window.canvas.draw_vector_annotations(painter)
                        ids = [c for c in draw.call_args_list if c.args[2] == display_track_id(7)]
                        self.assertTrue(ids, (mode, raster))
                        self.assertTrue(all(c.kwargs.get('italic') for c in ids), (mode, raster))
        finally:
            painter.end()

    def setUp(self):
        import ui.window as reviewer
        from PySide6.QtWidgets import QApplication
        from PySide6.QtCore import QSettings
        self.app = QApplication.instance() or QApplication([])
        self.fixture = MixedSourceTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        root = self.fixture.root
        ini = root/'window.ini'
        settings = QSettings(str(ini), QSettings.Format.IniFormat)
        settings.setValue('recovery/enabled', '0')
        settings.setValue('paths/recovery_dir', str(root/'recovery'))
        settings.setValue('paths/overlay_cache_dir', str(root/'layers'))
        settings.sync()
        with patch.object(reviewer, 'SETTINGS_INI_PATH', ini), patch.object(reviewer, 'ensure_settings_ini'):
            self.window = reviewer.MainWindow()
        self.addCleanup(self.close_window)
        csv = root/'review.csv'
        csv.write_text('frame,track_id,class,x,y,w,h,confidence,detected\n1,7,bee,500,10,4,6,90,1\n')
        self.window.load_annotation(csv)
        self.reviewed = self.window.session.working_df.copy()
        video = root/'video.mp4'
        self.window.session.set_video_info(video, fps=25, total_frames=20, width=640, height=480)
        self.window.current_frame = 5
        self.lab = self.window.inference_ui.lab
        self.lab.inference.raw_cache = self.fixture.raw
        self.lab.inference.raw_video = video
        self.lab.enabled = True
        self.lab.view = 'Mixed'
        self.lab.last = 20
        self.lab.metadata = {'class_names': {'0': 'bee'}}
        self.lab.b = self.fixture.result(1, 4, 8, (6,))
        self.lab.source.install(self.lab.b)
        self.lab.b = self.fixture.result(2, 12, 15)
        self.lab.source.install(self.lab.b)
        self.lab.refresh()

    def close_window(self):
        # Flush changed trail styles before discarding this temporary project.
        self.window.remember_project_display_styles()
        self.window.session.dirty = False
        self.window._recovery_enabled = False
        self.window.recovery_timer.stop()
        self.window.recovery_debounce_timer.stop()
        self.window.close()
        self.app.processEvents()

    def test_same_id_tables_selection_trails_and_raw_switch(self):
        import numpy as np
        import pandas as pd
        from PySide6.QtCore import Qt
        window, lab = self.window, self.lab
        window.tabs.setCurrentWidget(window.ids_table_widget)
        window.update_ids_table()
        table = window.ids_tables['bee']
        self.assertEqual(table.rowCount(), 3)
        keys = [tuple(table.item(i, 0).data(Qt.ItemDataRole.UserRole+8)) for i in range(3)]
        self.assertEqual(len(set(keys)), 3)
        for index, key in enumerate(keys):
            with patch.object(window, 'sync_video_to_frame'):
                window.ids_table_clicked(index, 0, table)
            self.assertEqual(lab.focus_key, key)
            rows = lab.source.track_rows(key)
            window.current_frame = rows[0]['frame']
            window.tabs.setCurrentWidget(window.track_table_widget)
            window.update_track_table()
            self.assertEqual(window.track_table.rowCount(), len(rows))
            points = window.tracking_input.pickable_trail_points(visible_only=False)
            self.assertEqual(set(points[:,1]), {r['frame'] for r in rows})
            expected = lab.rows(window.current_frame)[0]['x']
            with patch.object(window, 'opengl_overlay_requested', return_value=False):
                window.show_frame(window.current_frame, frame_override=np.zeros((480,640,3), dtype=np.uint8))
            self.assertEqual(window.canvas.overlay_items[0]['x'], expected)
            from rendering.overlay_data_store import OverlayStyle, FLAG_SELECTED
            _, dynamic = window.packet_gl_dynamic_items(window.current_frame, include_base=True)
            packet = window.build_overlay_packet(window.current_frame, generation=77, style=OverlayStyle(),
                trails=None, trail_config=None, manual_points=None, dynamic_items=dynamic,
                use_snapshot=True, selected_uids={'old-review'}, selected_track_ids={7})
            self.assertEqual(list(packet.track_ids), [7])
            self.assertTrue(packet.flags[0] & FLAG_SELECTED)
            other_frame = 13 if key[0] == 'raw' else 1
            _, other = window.packet_gl_dynamic_items(other_frame, include_base=True)
            packet = window.build_overlay_packet(other_frame, generation=78, style=OverlayStyle(),
                trails=None, trail_config=None, manual_points=None, dynamic_items=other,
                use_snapshot=True, selected_uids={'old-review'}, selected_track_ids={7})
            self.assertFalse(packet.flags[0] & FLAG_SELECTED)
            window.tabs.setCurrentWidget(window.ids_table_widget)
        lab.select_view('Raw')
        self.assertIsNone(lab.focus_key)
        self.assertFalse(lab.isolate_focus)
        window.update_ids_table()
        self.assertEqual(table.rowCount(), 1)
        lab.select_view('Mixed')
        self.assertEqual(lab.rows(6), [])
        pd.testing.assert_frame_equal(window.session.working_df, self.reviewed)

    def test_loop_shared_dialog_cancel_and_manual_seek(self):
        from ui.inference_dialogs import InferenceSettingsDialog
        window, lab = self.window, self.lab
        window.loop_check.setChecked(False)
        dialog = InferenceSettingsDialog(window.inference_ui)
        self.addCleanup(dialog.close)
        dialog.loop_check.setChecked(True)
        self.assertTrue(window.loop_check.isChecked())
        self.assertEqual(lab.loop_bounds(5), (4,8))
        lab.navigated(13)
        self.assertEqual(lab.loop_bounds(13), (12,15))
        with patch.object(window, 'show_frame'), patch.object(window, 'mpv_gl_playback_enabled', return_value=False):
            window.seek_frame(10)
        self.assertFalse(window.loop_check.isChecked())
        self.assertFalse(dialog.loop_check.isChecked())
        window.current_frame = 10
        with patch.object(window, 'sync_video_to_frame') as sync:
            window.loop_check.setChecked(True)
            sync.assert_called_once_with(12, update_panels=True)
        self.assertTrue(dialog.loop_check.isChecked())
        dialog.reject()
        self.assertTrue(window.loop_check.isChecked())
        self.assertEqual(len(lab.source.parts), 2)
        lab.select_view('Raw')
        self.assertEqual(lab.loop_bounds(10), (1,20))

    def test_loop_boundaries_forward_reverse_cpu_and_native(self):
        from contextlib import ExitStack
        from media.mpv import PlaybackState
        window, lab = self.window, self.lab
        for native in (False, True):
            for reverse in (False, True):
                with self.subTest(native=native, reverse=reverse), ExitStack() as stack:
                    window.current_frame = 4 if reverse else 8
                    window.playback_state = PlaybackState.PLAYING
                    window.play_next_due_time = 1
                    window.mpv_available = native
                    window.mpv_gl_correct_speed_warmup_timer.stop()
                    window.loop_check.setChecked(True)
                    for name in ('ensure_mpv_gl_correct_speed_video_surface', 'calibrate_mpv_gl_live_frame',
                                 'start_decode_worker', 'stop_decode_worker', 'native_set_paused'):
                        stack.enter_context(patch.object(window, name))
                    stack.enter_context(patch.object(window, 'playback_preserves_every_frame', return_value=True))
                    stack.enter_context(patch.object(window, 'native_playback_enabled', return_value=native and not reverse))
                    stack.enter_context(patch.object(window, 'mpv_gl_playback_enabled', return_value=native))
                    stack.enter_context(patch.object(window, 'reverse_playback_active', return_value=reverse))
                    seek = stack.enter_context(patch.object(window, 'begin_mpv_gl_seek'))
                    show = stack.enter_context(patch.object(window, 'show_frame'))
                    window.advance_playback()
                    expected = 8 if reverse else 4
                    if native and not reverse:
                        seek.assert_called_once_with(expected, update_panels=False)
                    else:
                        show.assert_called_once_with(expected, update_panels=False, sequential_skip=not reverse)
                    if reverse:
                        window.start_decode_worker.assert_called_once_with(expected,direction=-1)
                    self.assertTrue(lab.loop)


if __name__ == '__main__':
    unittest.main()
