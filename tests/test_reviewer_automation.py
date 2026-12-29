"""Headless automation checks. No hosted model, real user profile or pointer input."""
import json
import os
from pathlib import Path
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QTableWidget, QTableWidgetItem
import test_reviewer_api as fixtures
import test_tracking_interactive as tracking
from ui.reviewer_ai import cli_command, endpoint


class AutomationTests(unittest.TestCase):
    setUpClass = fixtures.ReviewerTests.__dict__['setUpClass']
    setUp = fixtures.ReviewerTests.setUp

    def wait(self, condition):
        deadline = time.monotonic() + 10
        while not condition() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.005)
        self.assertTrue(condition(), self.w.ai_dialog.log.toPlainText())

    def test_all_discovered_controls_are_addressable(self):
        # Inspect every item without activating callbacks that might write files,
        # launch a worker or open a native dialog.
        from ui.reviewer_controls import discover
        w, api = self.w, self.w.reviewer_api
        w.show()
        self.app.processEvents()
        before = QCursor.pos()
        items = api.call('controls', limit=5000)
        self.assertEqual(len(items), len(list(discover(w))))
        self.assertNotIn('ai_btn', items)
        self.assertNotIn('mcp_enable_check', items)
        self.assertIn('tracking.template_preview', items)
        for name, info in items.items():
            with self.subTest(name=name):
                result = api.call('control', name=name, verb='reveal', revision=api.revision(), allow_actions=True)
                self.assertEqual(result['type'], info['type'])
                if 'rows' in result:
                    self.assertEqual(api.call('table', name=name, limit=1)['total'], result['rows'])
                if not result['enabled'] or not result['visible']:
                    self.assertEqual(result['verbs'], [])
        self.assertEqual(QCursor.pos(), before)

    def test_pending_calibration_and_authorisation(self):
        w, api = self.w, self.w.reviewer_api
        self.assertIsNone(api.call('project', section='scale_draft')['scale_draft'])
        w.begin_scale_edit()
        try:
            self.assertIn('bars', api.call('project', section='scale_draft')['scale_draft'])
            self.assertTrue(api.call('state')['editing_scale'])
        finally:
            w.cancel_scale_edit()
        readonly = {t['name'] for t in api.tools()}
        writable = {t['name'] for t in api.tools(True)}
        self.assertEqual(readonly, set(api.capabilities()['read']) - {'snapshot'})
        self.assertEqual(writable - readonly, set(api.capabilities()['actions']))
        for name in writable - readonly:
            with self.assertRaises(PermissionError):
                api.call(name)

    def test_assistant_dock_and_private_controls(self):
        from ui.reviewer_controls import discover
        w = self.w
        w.settings.setValue('ai/provider', 'Codex')
        w.settings.setValue('ai/codex_executable', 'codex.exe')
        w.show()
        self.app.processEvents()
        self.assertIs(w.ai_btn.parentWidget(), w.open_files_btn.parentWidget())
        self.assertLess(w.ai_btn.geometry().right(), w.open_files_btn.x())
        self.assertEqual(w.ai_btn.width(), w.ai_btn.fontMetrics().horizontalAdvance('AI') + 14)
        w.ai_btn.click()
        dock = w.ai_dialog
        self.app.processEvents()
        self.assertEqual(w.dockWidgetArea(dock), Qt.RightDockWidgetArea)
        self.assertFalse(dock.options.isVisible())
        self.assertTrue(dock.prompt.isVisible())
        self.assertEqual(dock.address.text(), 'codex.exe')
        from PySide6.QtCore import QSignalBlocker
        from ui.reviewer_controls import check_surface

        def masked(widget):
            center = widget.mapTo(w, widget.rect().center())
            return any(rect.contains(center) for rect in check_surface(w, w))

        self.assertFalse(masked(w.ai_btn))
        self.assertFalse(masked(dock.prompt))
        self.assertNotIn(w.ai_btn, dict(discover(w)).values())
        dock.settings_btn.click()
        self.app.processEvents()
        self.assertTrue(dock.options.isVisible())
        self.assertFalse(masked(dock.key))
        with QSignalBlocker(dock.key):
            dock.key.setText('test-only')
            self.assertTrue(masked(dock.key))
            self.assertFalse(masked(dock.address))
            self.assertFalse(masked(dock.prompt))
            dock.settings_btn.click()
            self.assertFalse(masked(dock.prompt))
            dock.key.clear()
        dock.actions.setChecked(True)
        dock.prompt.setPlainText('Draft')
        dock.setFloating(True)
        self.app.processEvents()
        self.assertTrue(dock.isFloating())
        self.assertEqual(dock.prompt.toPlainText(), 'Draft')
        self.assertNotIn(dock.actions, dict(discover(w)).values())
        dock.setFloating(False)
        dock.close()
        self.assertTrue(dock.actions.isChecked())
        w.ai_btn.click()
        self.assertIs(w.ai_dialog, dock)
        dock.close()

    def test_opengl_export_controls_follow_preview(self):
        w, api = self.w, self.w.reviewer_api
        w.show()
        self.app.processEvents()
        def activate(name, verb='reveal', value=None):
            return api.call('control', name=name, verb=verb, value=value, allow_actions=True,
                            revision=api.revision())
        for backend in ('cpu', 'opengl', 'auto'):
            with patch.object(w, 'preview_overlay_backend', return_value=backend):
                w.sync_display_control_states()
                self.assertFalse(activate('overlay_export_backend_combo')['enabled'])
                for name in ('overlay_export_batch_spin', 'overlay_export_decode_queue_spin'):
                    self.assertEqual(activate(name)['enabled'], backend != 'cpu')
                    if backend != 'cpu':
                        self.assertEqual(activate(name, 'text', '4')['text'], '4')
                    else:
                        with self.assertRaises(ValueError):
                            activate(name, 'text', '2')

    def test_scale_menu_and_source_fields_without_opening_popup(self):
        from ui.reviewer_controls import discover
        w, api = self.w, self.w.reviewer_api
        w.show()
        w.show_calibration_page(w.scale_tab_widget)
        w.begin_scale_edit()
        try:
            points = [[20., 20.], [60., 25.], [100., 20.]]
            bar = dict(id='L1', role='metric_ruler', reference_frame=1, points=points,
                       lengths_cm=[dict(segment=i, cm=5.) for i in range(2)])
            w.scale_pending_bars = [bar]
            w.scale_pending_constraints = []
            w.scale_selected_lines = [0]
            w.scale_selected_point = (0, 0)
            w.sync_scale_panel()
            def use(name, verb='reveal', value=None):
                return api.call('control', name=name, verb=verb, value=value, allow_actions=True,
                                revision=api.revision())
            self.assertNotIn('text', use('scale_source_edits.0')['verbs'])
            bar['raw_observations'] = [dict(frame=1, source_px=p) for p in points]
            w.scale_evidence_changed()
            w.sync_scale_panel()
            self.assertIn('text', use('scale_source_edits.0')['verbs'])
            button = w.scale_settings_menu.parentWidget()
            name = next(key for key, value in discover(w) if value is button)
            menu = use(name)
            for action in (w.snap_tick_action, w.snap_bar_action):
                self.assertIn(action.text(), menu['menu'].values())
            index = w.scale_settings_menu.actions().index(w.scale_all_point_labels)
            self.assertNotEqual(use(name, 'menu', index)['menu_checked'], menu['menu_checked'])
            self.assertEqual(use(name, 'menu', index)['menu_checked'], menu['menu_checked'])
            self.assertFalse(w.scale_settings_menu.isVisible())
        finally:
            w.cancel_scale_edit()

    def test_session_preference_and_temporary_access(self):
        w = self.w
        self.assertTrue(w.mcp_enable_check.isChecked() and w.mcp_dialog.bridge.isListening())
        self.assertTrue(w.mcp_dialog.readonly.isChecked())
        w.mcp_enable_check.click()
        self.assertFalse(w.mcp_dialog.bridge.isListening())
        grid = w.mcp_btn.parentWidget().layout()
        self.assertEqual(grid.getItemPosition(grid.indexOf(w.mcp_btn))[0] + 1,
                         grid.getItemPosition(grid.indexOf(w.compact_save_check))[0])
        w.mcp_btn.click()
        d = w.mcp_dialog
        d.show_tools.click()
        self.assertTrue(d.catalogue.isVisible())
        self.assertIn('roi', {t['name'] for t in w.reviewer_api.tools(True)})
        for spec in w.reviewer_api.tools(True):
            self.assertIn(spec['name'] + '(', d.catalogue.toPlainText())
        d.readonly.click()
        self.assertTrue(d.bridge.isListening())
        config = d.config.toPlainText()
        self.assertFalse(d.bridge._actions)
        d.actions.click()
        self.assertTrue(d.bridge._actions)
        self.assertEqual(config, d.config.toPlainText())
        d.readonly.click()
        self.assertFalse(d.bridge._actions)
        self.assertFalse(w.display_settings_values()['ui/mcp_enabled'])
        d.off.click()
        self.assertFalse(d.bridge.isListening())
        w.mcp_enable_check.click()
        self.assertTrue(d.bridge.isListening())
        self.assertFalse(d.actions.isChecked())
        w.save_display_settings(scope='Others')
        ini = QSettings(w.settings.fileName(), QSettings.Format.IniFormat)
        self.assertEqual(int(ini.value('ui/mcp_enabled')), 1)
        self.assertNotIn('AR_REVIEWER_SESSION', Path(ini.fileName()).read_text(encoding='utf8'))
        w.mcp_enable_check.click()
        self.assertFalse(d.bridge.isListening())
        w.load_display_settings_from_ini()
        self.assertTrue(w.mcp_enable_check.isChecked() and d.bridge.isListening())

    def test_canvas_and_compact_scene(self):
        w, api = self.w, self.w.reviewer_api
        w.show()
        self.app.processEvents()
        w.canvas.overlay_frame_id = 5
        cursor = QCursor.pos()
        scene = api.call('scene', track_id=1)
        self.assertEqual(scene['boxes'][0][3:], [50, 20, 5, 5])
        for button in ('hover', 'wheel_up', 'wheel_down'):
            api.call('canvas', allow_actions=True, revision=scene['revision'], frame=5, points=[[50,20]],
                     button=button, modifiers=['ctrl'])
        self.assertEqual(QCursor.pos(), cursor)
        self.assertAlmostEqual(api.call('state')['zoom'], 1.0, places=3)
        jpg = api.call('image', format='jpeg', crop=[0, 0, 80, 60], max_side=40)
        self.assertEqual(jpg['size'], [40,30])
        self.assertTrue(jpg['jpeg'].startswith(b'\xff\xd8'))
        with self.assertRaises(ValueError):
            api.call('image', crop=[-1,0,20,20])
        with self.assertRaises(ValueError):
            api.call('shortcut', allow_actions=True, key='F4', modifiers=['alt'])

    def test_table_and_tabs(self):
        w, api = self.w, self.w.reviewer_api
        w.show()
        self.app.processEvents()
        target = api.call('control', name='script_btn', verb='reveal', allow_actions=True)
        self.assertTrue(target['visible'])
        w.auto_table = QTableWidget(2, 1, w)
        for i in range(2):
            w.auto_table.setItem(i, 0, QTableWidgetItem('before'))
        w.auto_table.show()
        for verb, value in [('set_cell', [0,0,'after']), ('check_cell', [0,0,True]),
                            ('select_many', [[0,0],[1,0]])]:
            api.call('control', name='auto_table', verb=verb, value=value, allow_actions=True)
        self.assertEqual(w.auto_table.item(0,0).text(), 'after')
        self.assertEqual(w.auto_table.item(0,0).checkState().value, 2)
        self.assertEqual(len(w.auto_table.selectedIndexes()), 2)

    def test_cell_widgets_and_private_editors(self):
        from PySide6.QtWidgets import QCheckBox, QComboBox, QDoubleSpinBox, QLineEdit, QWidget
        w, api = self.w, self.w.reviewer_api
        w.show()
        t = w.params = QTableWidget(1, 5, w)
        t.resize(650, 120)
        mode, weight, holder, locked, secret = QComboBox(), QDoubleSpinBox(), QWidget(), QComboBox(), QLineEdit()
        mode.addItems(['one', 'two'])
        locked.addItems(['a', 'b'])
        locked.setEnabled(False)
        secret.setEchoMode(QLineEdit.Password)
        secret.setText('private')
        checkbox = QCheckBox(holder)
        for col, editor in enumerate((mode, weight, holder, locked, secret)):
            t.setCellWidget(0, col, editor)
        t.show()
        self.app.processEvents()
        def change(col, op, arg):
            api.call('control', name='params', verb='cell_control',
                     value=[0, col, op, arg], allow_actions=True)
        page = api.call('table', name='params')
        self.assertNotIn('private', str(page))
        self.assertEqual(page['rows'][0]['editors']['0']['choices'], ['one', 'two'])
        change(0, 'index', 1)
        change(1, 'value', 1.5)
        change(2, 'check', True)
        self.assertEqual((mode.currentIndex(), weight.value(), checkbox.isChecked()), (1, 1.5, True))
        for col, op, arg in [(0, 'index', 2), (3, 'index', 1), (4, 'text', 'x'), (0, 'reveal', None)]:
            with self.assertRaises(ValueError):
                change(col, op, arg)

    def test_workflow_popup_can_return_a_choice_from_exec(self):
        from PySide6.QtCore import QPoint, QTimer
        from PySide6.QtWidgets import QMenu
        w, api = self.w, self.w.reviewer_api
        w.show()
        menu = QMenu(w)
        menu.setProperty('reviewerChoices', True)
        menu.addAction('copy')
        series = menu.addAction('series')
        errors = []
        def choose():
            try:
                name, = [n for n, item in api.call('controls').items()
                         if item.get('menu', {}).get('1') == 'series']
                api.call('control', name=name, verb='menu', value=1, allow_actions=True)
            except Exception as exc:
                errors.append(exc)
                menu.close()
        QTimer.singleShot(0, choose)
        timer = QTimer(menu)
        timer.timeout.connect(menu.close)
        timer.start(1500)
        chosen = menu.exec(QPoint(10, 10))
        timer.stop()
        self.assertFalse(errors, errors)
        self.assertIs(chosen, series)

    def test_range_reassign_delete_and_undo(self):
        w = self.w
        api = w.reviewer_api
        def invoke(kind, **options):
            return api.call('edit_range', kind=kind, track_id=1, start=3, end=6, revision=api.revision(),
                            allow_actions=True, **options)
        with patch.object(w, 'prepare_for_annotation_edit', return_value=True), \
             patch.object(w, 'require_video_index', return_value=True), patch.object(w, 'sync_video_to_frame'):
            initial = api.call('annotations', start=1, end=10)
            with self.assertRaises(ValueError):
                invoke('set_id', new_id=2)
            self.assertTrue(invoke('set_id', new_id=10))
            self.assertEqual(sum(row['track_id']==10 for row in api.call('annotations',start=1,end=10)['rows']), 4)
            api.call('undo', allow_actions=True)
            self.assertEqual(api.call('annotations', start=1, end=10), initial)
            self.assertTrue(invoke('delete'))
            self.assertEqual(api.call('annotations',start=1,end=10)['total'], 16)
            api.call('undo', allow_actions=True)
            self.assertEqual(api.call('annotations', start=1, end=10), initial)

    def test_menu_and_template_pointer(self):
        from PySide6.QtWidgets import QPushButton, QMenu
        from ui.tracking_widgets import TemplatePreview
        w, api = self.w, self.w.reviewer_api
        w.test_menu = QPushButton(w)
        menu = QMenu(w.test_menu)
        callback = []
        menu.addAction('Inspect', lambda: callback.append(True))
        menu.addAction('Unavailable').setEnabled(False)
        menu.addAction('Labels').setCheckable(True)
        w.test_menu.setMenu(menu)
        w.test_preview = TemplatePreview()
        w.test_preview.setParent(w)
        w.test_preview.resize(100,100)
        w.show()
        self.app.processEvents()
        api.call('control', name='test_menu', verb='menu', value=0, allow_actions=True)
        self.assertEqual(callback, [True])
        info = api.call('control', name='test_menu', verb='menu', value=2, allow_actions=True)
        self.assertEqual(info['menu_checked'], {'2': True})
        with self.assertRaises(ValueError):
            api.call('control', name='test_menu', verb='menu', value=1, allow_actions=True)
        api.call('control', name='test_preview', verb='pointer', allow_actions=True,
                 value={'button':'wheel_up', 'points':[[30,30]], 'modifiers':['ctrl']})
        self.assertGreater(w.test_preview.zoom, 1.)

    def test_server_profiles_and_permissions(self):
        from ui.reviewer_ai import AssistantDock
        w = self.w
        w.ai_btn.click()
        d = w.ai_dialog
        self.assertTrue(d.images.isChecked() and d.actions.isChecked())
        d.model.setText('example-model')
        d.language.setCurrentIndex(1)
        d.address.setText('https://test.invalid/v1')
        d.key.setText('credential-A')
        d.always.setChecked(True)
        self.assertFalse(d.actions.isChecked())
        d.provider.setCurrentIndex(1)
        self.assertTrue(d.actions.isChecked() and not d.always.isChecked())
        self.assertEqual(d.key.text(), '')
        d.key.setText('credential-B')
        d.address.setText('http://localhost:1111')
        self.assertEqual(d.key.text(), '')
        d.address.setText('http://127.0.0.1:11434/v1')
        self.assertEqual(d.key.text(), 'credential-B')
        d.provider.setCurrentIndex(0)
        d.reset()
        d.close()
        if os.name == 'nt':
            self.assertNotIn('credential-', Path(w.settings.fileName()).read_text(encoding='utf8'))
        copy = AssistantDock(w)
        self.assertEqual(copy.address.text(), 'https://test.invalid/v1')
        self.assertEqual(copy.key.text(), 'credential-A')
        self.assertEqual(copy.model.text(), 'example-model')
        self.assertEqual(copy.language.currentIndex(), 1)
        self.assertTrue(copy.always.isChecked())
        copy.actions.click()
        self.assertFalse(copy.always.isChecked())
        copy.key.clear()
        copy.provider.setCurrentIndex(1)
        copy.provider.setCurrentIndex(0)
        self.assertFalse(copy.key.text())
        copy.close()

    def test_range_edit_history_undo_and_redo(self):
        import pandas as pd
        w = self.w
        api = w.reviewer_api
        initial = w.session.working_df.copy()
        def change(kind, tid=1, start=3, end=6, **kwargs):
            return api.call('edit_range', kind=kind, track_id=tid, start=start, end=end,
                            revision=api.revision(), allow_actions=True, **kwargs)
        box = dict(x=14, y=21, w=8, h=9)
        with (patch.object(w, 'prepare_for_annotation_edit', return_value=True),
              patch.object(w, 'require_video_index', return_value=True), patch.object(w, 'sync_video_to_frame')):
            self.assertTrue(change('delete'))
            self.assertTrue(change('interpolate', start=4, end=5))
            self.assertEqual(w.session.track_frames(1), [1,2,4,5,7,8,9,10])
            self.assertTrue(change('swap', new_id=2))
            self.assertTrue(change('update_box', box=box))
            self.assertTrue(change('add', tid=10, box=box, label='bee'))
            self.assertEqual(api.call('scene', track_id=10)['boxes'][0][3], 14)
            with self.assertRaises(ValueError):
                change('add', tid=10, box=box, label='bee')
            self.assertEqual([cmd.op for cmd in w.session.commands],
                             ['delete', 'interpolate', 'swap_range', 'update_box', 'add'])
            for _ in range(5):
                api.call('undo', allow_actions=True)
                self.assertTrue(w.session.last_incremental)
            pd.testing.assert_frame_equal(w.session.working_df, initial, check_exact=True)
            for _ in range(5):
                api.call('redo', allow_actions=True)
            self.assertEqual(api.call('annotations', start=3, end=6, track_id=10)['total'], 4)

    def test_explicit_range_ignores_unrelated_ui_selection(self):
        w = self.w
        api = w.reviewer_api
        unrelated = api.call('scene', frame=5, track_id=2)['boxes'][0][0]
        with (patch.object(w, 'prepare_for_annotation_edit', return_value=True),
              patch.object(w, 'require_video_index', return_value=True), patch.object(w, 'sync_video_to_frame')):
            for all_frames in (False, True):
                w.all_frames_check.setChecked(all_frames)
                w.id_edit.setText('2')
                w.selected_track_ids = {2}
                w._local_box_selection = dict(revision=w.session.navigation_revision, ids={2},
                    text=w.range_edit.text(), ranges=[(5,5)], uids={unrelated}, over_time=True, manual_keys=frozenset())
                self.assertEqual(bool(w.local_box_selection_scope()), not all_frames)
                api.call('edit_range', kind='delete', track_id=1, start=3, end=5,
                         revision=api.revision(), allow_actions=True)
                self.assertEqual(w.session.track_frames(1), [1,2,6,7,8,9,10])
                self.assertEqual(w.session.track_frames(2), list(range(1,11)))
                self.assertEqual(w.command_history_frames(w.session.commands[-1]), '3-5')
                command = api.call('history', limit=1)['commands'][0]
                self.assertEqual((command['op'], int(command['ids']), command['frames']), ('delete',1,'3-5'))
                api.call('undo', allow_actions=True)

    def test_assistant_delete_before_start_across_seek(self):
        import pandas as pd
        w = self.w
        w.session.base_df.loc[w.session.base_df.track_id == 1, 'track_id'] = 15
        w.session.analysis_start_frame = 6
        w.session.rebuild()
        original = w.session.working_df.copy()
        w.ai_btn.click()
        d = w.ai_dialog
        d.provider.setCurrentText('Harness')
        d.language.setCurrentIndex(1)
        script = """import sys,json
m = json.load(sys.stdin)
assert 'Simplified Chinese' in m[0]['content']
state = json.loads(m[-1]['content'].split('Current state: ')[1])
print(json.dumps(dict(tool='edit_range', finish=True, arguments=dict(
    kind='delete', track_id=15, start=1, end=state['analysis_start_frame']-1))))
"""
        with (patch('ui.reviewer_ai.cli_command', return_value=(sys.executable, ['-c', script])),
              patch.object(w, 'prepare_for_annotation_edit', return_value=True),
              patch.object(w, 'require_video_index', return_value=True), patch.object(w, 'sync_video_to_frame')):
            for automatic in (False, True):
                d.always.setChecked(automatic)
                d.prompt.setPlainText('Delete the part before the start')
                d.send.click()
                self.assertFalse(d.progress.isHidden())
                if not automatic:
                    self.wait(d.approve.isEnabled)
                w.current_frame = 9 if not automatic else 4
                if not automatic:
                    d.approve.click()
                self.wait(d.send.isEnabled)
                self.assertEqual(d.steps, 1)
                self.assertEqual(w.session.track_frames(15), [6,7,8,9,10])
                self.assertEqual(w.session.track_frames(2), list(range(1,11)))
                row = w.pending_action_row(w.session.commands[-1])
                self.assertEqual(w.session.commands[-1].op, 'delete')
                self.assertIn(row['time'] + '  ' + row['op'], d.details.toPlainText())
                self.assertIn('15 · 1-5', d.log.toPlainText())
                self.assertTrue(d.progress.isHidden())
                w.reviewer_api.call('undo', allow_actions=True)
                pd.testing.assert_frame_equal(w.session.working_df, original, check_exact=True)

    def test_assistant_recheck_and_connection_error(self):
        w = self.w
        w.ai_btn.click()
        d = w.ai_dialog
        d.provider.setCurrentText('Harness')
        script = """import sys,json
m = json.load(sys.stdin)
if len(m)>2:
    assert 'No action taken' in m[-1]['content']
    print('Rechecked and left untouched')
else:
    print(json.dumps(dict(tool='edit_range', arguments=dict(kind='delete',track_id=1,start=1,end=4))))
"""
        with patch('ui.reviewer_ai.cli_command', return_value=(sys.executable, ['-c', script])):
            d.prompt.setPlainText('test change')
            d.send.click()
            self.wait(d.approve.isEnabled)
            w._annotation_revision += 1
            d.approve.click()
            self.wait(d.send.isEnabled)
            self.assertIn('Rechecked and left untouched', d.log.toPlainText())
            self.assertEqual(len(w.session.commands), 0)
            d.reset()
            d.prompt.setPlainText('test project boundary')
            d.send.click()
            w._document_load_generation = d.current_revision[0] + 1
            self.wait(d.send.isEnabled)
            self.assertIn('project changed', d.status.text())
            self.assertEqual(len(w.session.commands), 0)
        d.provider.setCurrentText('Ollama')
        d.address.setText('http://127.0.0.1:1/v1')
        d.model.setText('none')
        d.prompt.setPlainText('test connection')
        d.send.click()
        self.assertIn('Connecting', d.status.text())
        self.wait(d.send.isEnabled)
        self.assertIn('API request failed', d.status.text())
        self.assertTrue(d.progress.isHidden())

    def test_roi_geometry_action(self):
        w = self.w
        api = w.reviewer_api
        w.region_panel.commit(dict(schema='annotation-reviewer.roi', version=1, video=dict(width=200, height=100),
                                   enabled=True, shapes=[dict(id='a', op='include', type='circle',
                                                              center=[40, 45], radius=30)], apply={}))
        revision = api.revision()
        with self.assertRaises(PermissionError):
            api.call('roi', region=1, geometry=dict(radius=26))
        for geom in (dict(center=[10]), dict(radius=-1), dict(radius=float('nan')), dict(op='exclude')):
            with self.assertRaises(ValueError):
                api.call('roi', region=1, geometry=geom, revision=revision, allow_actions=True)
        result = api.call('roi', region=1, geometry=dict(center=[50, 49]), revision=revision, allow_actions=True)
        self.assertEqual(result['before']['radius'], 30)
        self.assertTrue(result['changed'])
        self.assertEqual(api.call('project', section='roi')['roi']['shapes'][0]['center'], [50, 49])
        self.assertFalse(result['annotations_changed'])

    def test_assistant_connection_shortcut_and_tool_retry(self):
        from PySide6.QtTest import QTest
        calls = []
        broken = '{"tool":"project","arguments":{}} sos'
        replies = ['OK', None, broken, '{"tool":"project","arguments":{"section":"roi"}}',
                   '### Checked\n\n**Done**', broken, broken]

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                calls.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
                answer = replies.pop(0)
                data = json.dumps({'choices': [{'message': {'content': answer}}]}).encode()
                self.send_response(200 if answer else 401)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        server = HTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.w.show()
        self.w.ai_btn.click()
        d = self.w.ai_dialog
        d.provider.setCurrentText('Codex')
        self.assertFalse(d.test_button.isEnabled())
        d.provider.setCurrentText('OpenAI compatible')
        d.address.setText('http://127.0.0.1:%d/v1' % server.server_port)
        d.model.setText('fixture')
        d.prompt.setPlainText('Read the current ROI')
        d.test_button.click()
        self.wait(d.send.isEnabled)
        self.assertIn('Connection successful', d.log.toPlainText())
        self.assertEqual([m['content'] for m in calls[0]['messages']], ['Connection test.', 'Reply only with OK.'])
        self.assertEqual(d.prompt.toPlainText(), 'Read the current ROI')
        d.test_button.click()
        self.wait(d.send.isEnabled)
        self.assertIn('401', d.log.toPlainText())
        self.w.activateWindow()
        d.prompt.setFocus()
        self.app.processEvents()
        QTest.keyClick(d.prompt, Qt.Key_Return, Qt.ControlModifier)
        self.wait(lambda: len(calls) >= 5 and d.send.isEnabled())
        text = d.log.toPlainText()
        self.assertNotIn('sos', text)
        self.assertNotIn('**', text)
        self.assertRegex(text, r'(?s)Checked.*Done.*project.*\d\d:\d\d:\d\d$')
        d.prompt.setPlainText('Try again')
        d.send.click()
        self.wait(d.send.isEnabled)
        self.assertIn('This step did not run', d.log.toPlainText())
        self.assertFalse(replies)

    def test_local_api_approval_and_image(self):
        requests = []
        rev = self.w.reviewer_api.revision()
        replies = [json.dumps({'tool': 'scene', 'arguments': {}}),
                   json.dumps({'tool': 'image', 'arguments': {'max_side': 256, 'format': 'jpeg'}}),
                   json.dumps({'tool': 'control', 'arguments': {'name': 'script_btn', 'verb': 'reveal', 'revision': rev}}),
                   'Finished.']

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                requests.append((self.path, json.loads(self.rfile.read(int(self.headers['Content-Length'])))))
                data = json.dumps({'choices': [{'message': {'content': replies.pop(0),
                    'reasoning_summary': 'Public explanation', 'reasoning_content': 'private-field'}}]}).encode()
                self.send_response(200)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        server = HTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        w = self.w
        w.show()
        self.app.processEvents()
        w.ai_btn.click()
        d = w.ai_dialog
        d.provider.setCurrentIndex(1)
        d.address.setText('http://127.0.0.1:%d/v1' % server.server_port)
        d.model.setText('fixture')
        d.key.setText('test-only-no-disclosure')
        d.actions.setChecked(True)
        d.images.setChecked(True)
        d.prompt.setPlainText('Inspect and open File')
        before = w.command_mode_tabs.currentIndex()
        d.send.click()
        self.wait(d.approve.isEnabled)
        self.assertEqual(before, w.command_mode_tabs.currentIndex())
        self.assertNotIn('test-only-no-disclosure', str(w.reviewer_api.call('controls')))
        self.assertIn('boxes', requests[1][1]['messages'][-1]['content'])
        self.assertEqual(requests[0][0], '/v1/chat/completions')
        self.assertIn('data:image/jpeg', str(requests[2]))
        d.approve.click()
        self.wait(d.send.isEnabled)
        self.assertIn('Finished.', d.log.toPlainText())
        self.assertRegex(d.log.toPlainText(), r'\d\d:\d\d:\d\d  You\nInspect')
        self.assertNotIn('AI ·', d.log.toPlainText())
        self.assertNotIn('AI\n', d.log.toPlainText())
        self.assertTrue(d.details.isHidden())
        d.details_btn.click()
        self.assertTrue(d.details.isVisible())
        self.assertIn('Public explanation', d.details.toPlainText())
        self.assertNotIn('private-field', d.details.toPlainText() + d.log.toPlainText())
        d.details_btn.click()
        self.assertTrue(d.details.isHidden())
        self.assertLess(len(requests[0][1]['messages'][0]['content']), 2200)
        self.assertIs(w.command_mode_tabs.currentWidget(), w.file_tab_widget)
        d.close()
        w.ai_btn.click()
        self.assertEqual(d.key.text(), 'test-only-no-disclosure')
        self.assertTrue(d.actions.isChecked() and d.images.isChecked())

    def test_workflow_dialog_choices(self):
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication, QDialogButtonBox
        w, api = self.w, self.w.reviewer_api
        w.show()
        self.app.processEvents()
        observed = []
        def interact():
            dialog = QApplication.activeModalWidget() or w._merge_overlap_dialog
            try:
                choices = [name for name, detail in api.call('controls', visible_only=True).items()
                           if 'click' in detail['verbs'] and isinstance(api._widget(name).parent(), QDialogButtonBox)
                           and api._widget(name).window() is dialog]
                observed.append(len(choices))
                button = dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok)
                if button is None:
                    button = dialog.keep_second_btn
                name = next(name for name in choices if api._widget(name) is button)
                api.call('control', name=name, verb='click', allow_actions=True, revision=api.revision())
            finally:
                if dialog.isVisible():
                    dialog.reject()
        QTimer.singleShot(0, interact)
        self.assertEqual(w.scale_review_options('Test', 'Review', [('radius', 'Radius', 10)]), {'radius':'10'})
        QTimer.singleShot(0, interact)
        from PySide6.QtWidgets import QMessageBox
        self.assertEqual(w.confirm_merge_overlap(1, 2, (3,4)), QMessageBox.No)
        self.assertEqual(observed, [2,5])

    def test_permissions_and_mcp_toml(self):
        import tomllib
        w = self.w
        w.show()
        w.ai_btn.click()
        d = w.ai_dialog
        d.settings_btn.click()
        self.app.processEvents()
        modes = (d.readonly, d.actions, d.always)
        self.assertEqual(len({b.y() for b in modes}), 1)
        for button in modes:
            button.click()
            self.assertEqual([b for b in modes if b.isChecked()], [button])
        self.assertTrue(w.mcp_dialog.readonly.isChecked())
        from tempfile import TemporaryDirectory
        from ui.reviewer_bridge import ReviewerBridge
        dlg = w.mcp_dialog
        with TemporaryDirectory() as root, patch('ui.reviewer_bridge.QApplication.clipboard') as clipboard:
            file = dlg.bridge.profile = Path(root, 'profile.json')
            dlg.toml.click()
            text = clipboard.return_value.setText.call_args.args[0]
            entry = tomllib.loads(text)['mcp_servers']['reviewer']
            temporary = json.loads(dlg.config.toPlainText())['mcpServers']['reviewer']
            self.assertEqual(entry['env'], {'AR_REVIEWER_DISCOVERY': str(file)})
            self.assertEqual(entry['args'], temporary['args'])
            self.assertNotIn(temporary['env']['AR_REVIEWER_SESSION'], text)
            old = json.loads(file.read_bytes())
            self.assertEqual(old['session'], temporary['env']['AR_REVIEWER_SESSION'])
            self.assertEqual(len(old['tools']), len(w.reviewer_api.tools(True)))
            other = ReviewerBridge(w.reviewer_api)
            other.profile = file
            other.start()
            try:
                with self.assertRaises(RuntimeError):
                    other.publish()
            finally:
                other.stop()
            self.assertEqual(old, json.loads(file.read_bytes()))
            dlg.off.click()
            self.assertFalse(json.loads(file.read_bytes())['session'])
            dlg.readonly.click()
            self.assertNotEqual(old['session'], json.loads(file.read_bytes())['session'])
            dlg.off.click()

    def test_codex_reroute_is_reported(self):
        w = self.w
        w.ai_btn.click()
        d = w.ai_dialog
        server = d.server
        server.busy, server.thread, server.turn_id = True, 'chat', 'turn'
        server._event(dict(method='model/rerouted', params=dict(threadId='chat', turnId='turn',
                                                               fromModel='requested', toModel='served')))
        self.assertIn('requested → served', d.details.toPlainText())
        server.close()

    def test_chat_retrieval_and_http_models(self):
        requests = []
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.reply({'data': [{'id': 'demo'}]})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                requests.append(body)
                if self.path.endswith('/embeddings'):
                    self.reply({'data': [{'index': i, 'embedding': [1, 0] if 'hive' in text else [0, 1]}
                                         for i, text in enumerate(body['input'])]})
                else:
                    self.reply({'choices': [{'message': {'content': 'done'}}]})

            def reply(self, body):
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        server = HTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        w = self.w
        w.show()
        w.ai_btn.click()
        d = w.ai_dialog
        d.address.setText('http://127.0.0.1:%d/v1' % server.server_port)
        with patch.object(d.models, 'showPopup'):
            d.refresh_models.click()
            self.wait(d.send.isEnabled)
        d.models.setCurrentText('demo')
        self.assertFalse(d.recall.isChecked())
        d.recall.click()
        d.vector_provider.setCurrentText('OpenAI compatible')
        d.vector_base.setText(d.address.text())
        d.vector_model.setText('embed')
        d.vector_dialog.accept()
        for i in ('blue hive', 'unrelated', '1', '2', '3'):
            d.history += [dict(role='user', content=i), dict(role='assistant', content='ok')]
        d.prompt.setPlainText('hive colour?')
        d.send.click()
        self.wait(d.send.isEnabled)
        self.assertEqual(len(requests), 3)
        self.assertNotIn('Current state', str(requests[:2]))
        self.assertIn('blue hive', str(requests[-1]))
        self.assertNotIn('unrelated', str(requests[-1]))
        self.assertNotIn('reasoning_effort', requests[-1])
        w._document_load_generation = d.project_generation + 1
        d.check_project()
        self.assertFalse(d.history or d.recall.isChecked() or d.vector_cache)

    def test_provider_routes_and_images(self):
        from ui.reviewer_providers import PROVIDERS, EMBEDDINGS, http_request, http_reply, vector_request, vectors
        image = 'data:image/jpeg;base64,Zm9v'
        messages = [dict(role='system', content='system'), dict(role='user', content='test'),
                    dict(role='assistant', content='question'), dict(role='user', content=[
                        dict(type='text', text='image'), dict(type='image_url', image_url=dict(url=image))])]
        for name, (_, protocol, base) in PROVIDERS.items():
            if protocol == 'cli':
                continue
            with self.subTest(provider=name):
                req, body = http_request(protocol, base, 'demo', 'dummy-token', messages)
                self.assertNotIn('dummy-token', req.url().toString() + str(body))
                self.assertIn('Zm9v', str(body))
                header = {'messages': b'x-api-key', 'gemini': b'x-goog-api-key'}.get(protocol, b'Authorization')
                self.assertIn(b'dummy-token', bytes(req.rawHeader(header.decode())))
                self.assertIn('system', str(body))
        for name, (protocol, base) in EMBEDDINGS.items():
            with self.subTest(vector=name):
                req, body = vector_request(protocol, base, 'demo', 'dummy-token', ['question'], True)
                self.assertNotIn('dummy-token', req.url().toString() + str(body))
                self.assertIn('question', str(body))
                row = [3, 4]
                shape = {'embedding': {'data': [dict(index=0, embedding=row)]}, 'minimax': dict(vectors=[row]),
                         'gemini_embed': dict(embeddings=[dict(values=row)]), 'ollama_embed': dict(embeddings=[row])}
                self.assertEqual(vectors(protocol, shape[protocol], 1), [[.6, .8]])
                with self.assertRaises(ValueError):
                    vectors(protocol, shape[protocol], 2)
        with self.assertRaises(ValueError):
            endpoint('https://example.org', 'gemini', '../other')
        with self.assertRaises(ValueError):
            http_reply('responses', dict(status='incomplete', output=[]))
        self.assertEqual(http_reply('messages', dict(content=[{'type': 'thinking'},
                         {'type': 'text', 'text': 'ok'}]))[0], 'ok')
        self.assertEqual(http_reply('responses', dict(output=[dict(type='message',
                         content=[dict(type='output_text', text='ok')])]))[0], 'ok')
        self.assertEqual(http_reply('gemini', dict(candidates=[dict(content=dict(parts=[
            dict(thought=True, text='internal'), dict(text='ok')]))]))[0], 'ok')
        self.assertEqual(http_reply('ollama', dict(message=dict(content='ok', thinking='internal')))[0], 'ok')

    def test_codex_process_lifetime_and_thread_resume(self):
        from tempfile import TemporaryDirectory
        from ui.reviewer_codex import server_command
        w = self.w
        w.show()
        w.ai_btn.click()
        d = w.ai_dialog
        d.provider.setCurrentText('Codex')
        d.address.setText(sys.executable)
        self.assertIsNone(d.server.process)
        self.assertEqual(d.server.idle.interval(), 120000)
        with TemporaryDirectory() as root, patch('ui.reviewer_ai.QStandardPaths') as paths:
            paths.writableLocation.return_value = root
            fixture = Path(root) / 'server.py'
            fixture.write_text("""
import json, sys
def emit(**msg):
    print(json.dumps(msg), flush=True)
n = 0
for line in sys.stdin:
    event = json.loads(line)
    if 'id' not in event:
        continue
    method, args = event['method'], event['params']
    if method == 'initialize':
        result = {}
    elif method == 'model/list':
        result = dict(data=[dict(model='demo', supportedReasoningEfforts=[dict(reasoningEffort='low')])])
    elif method == 'config/read':
        result = dict(config=dict(mcp_servers={'reviewer': {}}))
    elif method in ('thread/start', 'thread/resume'):
        assert args['config']['mcp_servers']['reviewer']['enabled'] is False
        assert args['modelProvider'] == 'openai' and args['model'] == 'demo'
        if method == 'thread/start':
            assert args['ephemeral'] is False
        else:
            assert args['threadId'] == 'session'
            n = 2
        result = dict(thread=dict(id='session'))
    elif method == 'turn/start':
        assert len(args['input']) == 1 and args['effort'] == 'low'
        n += 1
        result = dict(turn=dict(id=str(n)))
    emit(id=event['id'], result=result)
    if method == 'turn/start':
        emit(method='item/completed', params=dict(threadId='session',turnId=str(n),
             item=dict(type='agentMessage', text='Answer ' + str(n))))
        emit(method='turn/completed',params=dict(threadId='session',turn=dict(id=str(n),status='completed')))
""", encoding='utf8')
            w.session.video_path = Path(root) / 'demo.mp4'
            d.save_chat.setChecked(True)
            self.assertFalse(d.server.process)
            def command(program, https):
                self.assertNotIn('reviewer_https', str(server_command(program, https)))
                return sys.executable, ['-u', str(fixture)]
            d.codex_https_only = True
            with patch('ui.reviewer_codex.server_command', command):
                d.refresh_models.click()
                self.wait(d.send.isEnabled)
                self.assertIsNone(d.server.process)
                self.assertEqual(d.catalog, {'demo': ['low']})
                d.models.setCurrentText('demo')
                self.assertEqual(d.effort.count(), 2)
                d.effort.setCurrentIndex(1)
                for n in (1, 2, 3):
                    d.prompt.setPlainText('test')
                    d.send.click()
                    self.wait(d.send.isEnabled)
                    self.assertEqual(d.history[-1]['content'], 'Answer ' + str(n))
                    self.assertTrue(d.chat_path.exists())
                    if n == 1:
                        p = d.server.process
                        d.server.idle.setInterval(250)
                    if n == 2:
                        self.assertIs(p, d.server.process)
                        self.wait(lambda: d.server.process is None)
                        d.provider.setCurrentText('Harness')
                        self.assertFalse(d.history)
                        d.provider.setCurrentText('Codex')
                        self.assertEqual(d.thread_id, 'session')
                        self.assertIn('Answer 2', d.log.toPlainText())
                d.close()
                self.assertIsNone(d.server.process)
                d.reset()
                self.assertFalse(d.chat_path.exists())
                self.assertFalse(d.thread_id)

    def test_codex_auto_and_explicit_paths(self):
        from ui.reviewer_ai import resolve_codex
        self.assertEqual(Path(resolve_codex(sys.executable)), Path(sys.executable))
        if os.name == 'nt':
            # Restoring all of os.environ drops empty Git variables on Windows.
            with patch('ui.reviewer_ai.os.environ', dict(os.environ, CODEX_APP_RUNTIME_CLI_PATH='')), \
                    patch('ui.reviewer_ai.shutil.which', return_value=None), \
                    patch('ui.reviewer_ai._desktop_codex', return_value='new.exe') as registered:
                self.assertIsNone(resolve_codex('C:/custom/missing.exe'))
                registered.assert_not_called()
                self.assertEqual(resolve_codex('codex'), 'new.exe')
                old = 'C:/WindowsApps/OpenAI.Codex_1_2p2nqsd0c76g0/app/resources/codex.exe'
                self.assertEqual(resolve_codex(old), 'new.exe')

    def test_codex_image_attachment_and_literal_chat(self):
        import numpy as np
        from PySide6.QtGui import QImage
        w, api = self.w, self.w.reviewer_api
        w.ai_btn.click()
        d = w.ai_dialog
        d.provider.setCurrentText('Codex')
        d.reuse.setChecked(False)
        self.assertTrue(d.images.isEnabled())
        self.assertTrue(d.images.isChecked())
        with self.assertRaises(ValueError):
            api.call('image', layer='source')
        w.frame_cache[5] = np.zeros((100,200,3), dtype=np.uint8)
        w.frame_cache[5][10:20, 60:80, 2] = 255
        image = api.call('image', layer='source', crop=[60,10,20,10], max_side=10)
        self.assertEqual(image['size'], [10,5])
        self.assertEqual(QImage.fromData(image['png']).pixelColor(0,0).name(), '#ff0000')
        d.images.setChecked(True)
        script = """import sys,json
from pathlib import Path
prompt = json.load(sys.stdin)
if '--image' in sys.argv:
    data = Path(sys.argv[sys.argv.index('--image')+1]).read_bytes()
    assert data[1:4]==b'PNG' and 'Attached image 1' in prompt[-1]['content']
    answer='Image received'
else:
    answer=json.dumps(dict(tool='image', arguments=dict(layer='source')))
Path(sys.argv[3]).write_text(answer)
"""
        def adapter(provider, program, model, output, **kwargs):
            return sys.executable, ['-c', script, 'unused', 'reply', str(output), '-']
        with patch('ui.reviewer_ai.cli_command', side_effect=adapter):
            d.prompt.setPlainText('first line\n<b>second line</b>')
            d.send.click()
            self.wait(d.send.isEnabled)
        self.assertIn('Image received', d.log.toPlainText())
        self.assertFalse(d.attachments)
        self.assertIsNone(d.temp)
        for literal in ('first line', '<b>second line</b>', 'Image received'):
            cursor = d.log.document().find(literal)
            self.assertFalse(cursor.isNull())
            user = literal != 'Image received'
            self.assertTrue(cursor.blockFormat().alignment() & (Qt.AlignRight if user else Qt.AlignLeft))
            if user:
                color = cursor.charFormat().foreground().color()
                self.assertGreater(color.blue(), color.red())
            else:
                self.assertEqual(cursor.charFormat().foreground().style(), Qt.NoBrush)

    def test_filter_tree_templates_and_batch_drop(self):
        from ui.tables import DropVideoTableWidget
        w, api = self.w, self.w.reviewer_api
        w.show()
        self.app.processEvents()
        def control(name, verb, value=None):
            return api.call('control', name=name, verb=verb, value=value, revision=api.revision(), allow_actions=True)
        name = 'filter.rows.tree'
        control(name, 'reveal')
        tree = w.filter_rows_editor
        tree.tree.clear()
        group = tree.add_group()
        item = tree.add_condition()
        self.assertEqual(api.call('items', name=name, path=[0])['items'][0]['path'], [0,0])
        control(name, 'check_item', [[0,0], False])
        self.assertEqual(item.checkState(0), Qt.Unchecked)
        control(name, 'expand', [[0], False])
        self.assertFalse(group.isExpanded())
        control(name, 'expand', [[0], True])
        control(name, 'choose', [0,0])
        self.assertIs(tree.tree.currentItem(), item)
        with self.assertRaises(ValueError):
            control(name, 'choose', [-1])
        from PySide6.QtWidgets import QListWidget
        w.samples = QListWidget(w)
        w.samples.addItems(['a', 'b'])
        w.samples.show()
        control('samples', 'choose', [1])
        self.assertTrue(api.call('items', name='samples')['items'][1]['selected'])
        w.queue = DropVideoTableWidget(w)
        w.queue.show()
        sent = []
        w.queue.filesDropped.connect(sent.extend)
        with self.assertRaises(ValueError):
            control('queue', 'drop_videos', ['relative.mp4'])
        control('queue', 'drop_videos', [str(Path(__file__).resolve())])
        self.assertEqual(sent, [str(Path(__file__).resolve())])

    def test_history_and_tracking_patch_undo_types(self):
        import pandas as pd
        from core.reviewer_core import EditCommand
        w, api = self.w, self.w.reviewer_api
        session = w.session
        df = session.working_df
        df['x'] = df.x.astype(float)
        df['association_route'] = pd.Series(['track'] * len(df), dtype='string')
        df.loc[df.index[0], 'association_route'] = pd.NA
        before = df.copy()
        row = df.iloc[0].to_dict()
        session.add_command(EditCommand('tracking_session', dict(added_rows=[], removed_rows=[row],
                            modified_rows=[dict(row, x=19., association_route=None)])))
        self.assertEqual(api.call('history', limit=1)['commands'][0]['op'], 'tracking_session')
        self.assertEqual(api.call('annotations', start=1, end=8, track_id=1)['total'], 8)
        session.undo()
        pd.testing.assert_frame_equal(before, session.working_df)
        self.assertEqual(api.call('history', redo=True)['total'],1)

    def test_save_as_new_local_sqlite(self):
        from core.annotation_store import load_annotations
        w, api = self.w, self.w.reviewer_api
        w.verify_before_save_check.setChecked(False)
        w.save_btn.setEnabled(True)
        out = Path(w.settings.fileName()).parent / 'copy.sqlite'
        def save(path):
            return api.call('save_as', path=str(path), revision=api.revision(), allow_actions=True)
        for path in ('relative.sqlite', out.with_suffix('.py')):
            with self.assertRaises(ValueError):
                save(path)
        with patch('ui.operations.file.QMessageBox.critical') as failed, \
                patch('ui.operations.file.QFileDialog.getSaveFileName') as choose, \
                patch('ui.operations.file.QMessageBox.information'):
            self.assertTrue(save(out)['saving'])
            deadline=time.monotonic()+12
            while api.call('state')['saving'] and time.monotonic()<deadline:
                self.app.processEvents()
                time.sleep(.01)
            self.app.processEvents()
            self.assertFalse(api.call('state')['saving'])
            failed.assert_not_called()
            choose.assert_not_called()
            self.assertEqual(len(load_annotations(out)[0]),20)
            with self.assertRaises(ValueError):
                save(out)

    def test_harness_and_transport_guards(self):
        for url in ('http://example.com', 'https://bad:pass@test.io', 'file:///example'):
            with self.assertRaises(ValueError):
                endpoint(url)
        for name in ('Codex', 'Claude Code'):
            args = cli_command(name, sys.executable, 'fixture', 'reply.txt')[1]
            self.assertIn('read-only' if name == 'Codex' else '--tools', args)
        args = cli_command('Codex', sys.executable, '', 'reply.txt', https_only=True)[1]
        self.assertIn('supports_websockets=false', ' '.join(args))
        self.assertNotIn('base_url', ' '.join(args))
        self.assertIn('read-only', args)
        self.assertEqual(args[-1], '-')
        self.w.ai_btn.click()
        d = self.w.ai_dialog
        d.provider.setCurrentIndex(5)
        d.prompt.setPlainText('Return a summary')
        adapter = [sys.executable, ['-c', 'import sys,json; print(json.load(sys.stdin)[-1]["role"]+" test passed")']]
        with patch('ui.reviewer_ai.cli_command', return_value=adapter):
            d.send.click()
            self.wait(d.send.isEnabled)
        self.assertIn('user test passed', d.log.toPlainText())


class TrajectoryActions(unittest.TestCase):
    setUpClass = tracking.TrackingInteractiveTests.__dict__['setUpClass']
    setUp = tracking.TrackingInteractiveTests.setUp
    tearDown = tracking.TrackingInteractiveTests.tearDown
    populate = tracking.TrackingInteractiveTests.populate

    def test_tracking_and_anchor_edits(self):
        self.populate()
        api = self.window.reviewer_api
        self.panel.curve_start.setValue(1)
        self.panel.curve_end.setValue(9)
        self.ctrl.start_curve()
        def curve(kind, **args):
            return api.call('trajectory', kind=kind, allow_actions=True, revision=api.revision(), **args)
        original = api.call('trajectory_state')
        preview = curve('add', frame=5)
        self.assertIn('5', preview['anchors'])
        after = curve('move', frame=5, points=[[55,70]], version=preview['version'])
        self.assertEqual(after['points'][4], [5,55,70])
        from unittest.mock import Mock
        motion = Mock()
        motion.to_reference.side_effect = lambda frames, points: points + [3, 7]
        with patch.object(self.ctrl.curve_preview, 'camera_motion', motion):
            reference = curve('move', frame=5, points=[[55,70]], space='source')
            self.assertEqual(reference['points'][4], [5,58,77])
            curve('undo')
        with self.assertRaises(ValueError):
            curve('apply', version=preview['version'])
        self.assertEqual(curve('undo')['points'], original['points'])
        self.assertEqual(curve('redo')['points'], after['points'])
        self.assertFalse(curve('discard')['preview'])
        self.ctrl.manual_active = True
        live = api.call('tracking', kind='point', frame=1, x=15, y=35, allow_actions=True, revision=api.revision())
        self.assertEqual(live['points'][0], [1,15,35])
        restored = api.call('tracking', kind='undo', allow_actions=True, revision=api.revision())
        self.assertEqual(restored['points'][0], [1,35,60])
