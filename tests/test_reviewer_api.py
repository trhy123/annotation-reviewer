"""Offscreen GUI checks and an optional real stdio round trip."""
import importlib.util
import json
import os
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import QTimer
from PySide6.QtGui import QAction, QCursor
from PySide6.QtWidgets import QComboBox, QDialog, QLineEdit, QMessageBox, QPushButton, QTableWidget, QTableWidgetItem
import test_edit_interaction_followup as fixtures


class ReviewerTests(unittest.TestCase):
    setUpClass = fixtures.EditInteractionFollowupTests.__dict__['setUpClass']
    setUp = fixtures.EditInteractionFollowupTests.setUp

    def session_config(self):
        config = json.loads(self.w.mcp_dialog.config.toPlainText())
        return config['mcpServers']['reviewer']['env']['AR_REVIEWER_SESSION']

    def run_client(self, code, session):
        env = dict(os.environ, AR_REVIEWER_SESSION=session)
        proc = subprocess.Popen([sys.executable, '-B', '-c', code], env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True)
        deadline = time.monotonic() + 40
        try:
            while proc.poll() is None and time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(.005)
            if proc.poll() is None:
                proc.kill()
                self.fail('Client timed out')
            output, _ = proc.communicate()
            self.assertEqual(proc.returncode, 0, output)
            return output
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()

    def test_controls_tables_and_privacy(self):
        w = self.w
        api = w.reviewer_api
        w.show()
        self.app.processEvents()
        w.example = QLineEdit(w)
        w.example.show()
        w.password = QLineEdit(w)
        w.password.setEchoMode(QLineEdit.Password)
        w.password.show()
        items = api.call('controls')
        self.assertNotIn('password', items)
        self.assertNotIn('mcp_btn', items)
        self.assertIn('command_mode_tabs', items)
        self.assertIn('anchor_field_edits.a.id', items)
        self.assertIn('text', items['example']['verbs'])
        with self.assertRaises(PermissionError):
            api.call('control', name='example', verb='text', value='x')
        api.call('control', name='example', verb='text', value='abc', allow_actions=True)
        self.assertEqual(w.example.text(), 'abc')
        api.call('control', name='command_mode_tabs', verb='index',
                 value=w.command_mode_tabs.indexOf(w.file_tab_widget), allow_actions=True)
        self.assertEqual(w.command_mode_tabs.currentWidget(), w.file_tab_widget)
        self.assertIn('script_btn', api.call('controls', visible_only=True))
        w.example.setDisabled(True)
        with self.assertRaises(ValueError):
            api.call('control', name='example', verb='text', value='x', allow_actions=True)
        w.table = QTableWidget(3, 2, w)
        w.table.setItem(1, 1, QTableWidgetItem('b'))
        w.table.show()
        clicks = []
        w.table.horizontalHeader().sectionClicked.connect(clicks.append)
        api.call('control', name='table', verb='header', allow_actions=True,
                 value=dict(axis='horizontal', points=[[12, 6]]))
        self.assertEqual(clicks, [0])
        page = api.call('table', name='table', offset=1, limit=1)
        self.assertEqual(page['rows'][0]['cells'][1], 'b')
        api.call('control', name='table', verb='select', value=[1, 1], allow_actions=True)
        self.assertEqual(w.table.currentRow(), 1)
        dialog = QMessageBox(w)
        dialog.setText('Confirm?')
        dialog.open()
        try:
            self.assertEqual(api.call('controls'), {})
            with self.assertRaises(RuntimeError):
                api.call('seek', frame=2, allow_actions=True)
        finally:
            dialog.reject()

    def test_export_progress_is_a_reviewer_dialog(self):
        from pathlib import Path
        from ui.export_window import ExportProgressWindow
        w = self.w
        w.show()
        api = w.reviewer_api
        dialog = w.export_progress_dialog = ExportProgressWindow(Path("example.mp4"), w)
        try:
            dialog.show()
            self.app.processEvents()
            close = "export_progress.close_btn"
            self.assertFalse(api.call("controls", query=close)[close]["enabled"])
            dialog.mark_canceled()
            info = api.call("window_info", layer="dialog", name=close)
            self.assertEqual(info["title"], dialog.windowTitle())
            self.assertTrue(api.call("image", layer="dialog", name=close)["png"])
            api.call("control", name=close, verb="click", allow_actions=True)
            self.assertFalse(dialog.isVisible())
            self.assertNotIn(close, api.call("controls", query=close))
        finally:
            dialog.reject()

    def test_window_images_inputs_and_bound_confirmations(self):
        from PySide6.QtGui import QImage
        w = self.w
        api = w.reviewer_api
        w.show()
        w.number = QLineEdit(w)
        w.number.setGeometry(30,30,125,32)
        w.number.show()
        self.app.processEvents()
        self.assertEqual(api.call('controls',query='number')['number']['rect'],[30,30,125,32])
        api.call('control',name='number',verb='text',value='15',allow_actions=True)
        api.call('shortcut',key='Backspace',target='number',allow_actions=True)
        self.assertEqual(w.number.text(),'1')
        self.assertEqual(api.call('image',layer='control',name='number')['logical_size'],[125,32])
        self.assertEqual(api.call('window_info')['size'],[w.width(),w.height()])
        w.number.setEchoMode(QLineEdit.Password)
        result = api.call('image',layer='window',crop=[30,30,125,32])
        img = QImage.fromData(result['png'])
        self.assertFalse(img.isNull())
        self.assertEqual(img.pixelColor(img.width()//2,img.height()//2),w.palette().window().color())
        self.assertNotIn('number',api.call('controls'))
        private = QDialog(w)
        private.setProperty('reviewerPrivate',True)
        private.open()
        self.app.processEvents()
        with self.assertRaises(PermissionError):
            api.call('image',layer='dialog')
        private.close()
        box = QMessageBox(QMessageBox.Question,'Edit','First?',QMessageBox.Yes|QMessageBox.No,w)
        box.open()
        self.app.processEvents()
        with self.assertRaises(ValueError):
            api.call('window_info',layer='dialog')
        box.setProperty('reviewerPrompt',True)
        old = api.call('window_info',layer='dialog')
        self.assertTrue(api.call('image',layer='dialog')['png'])
        box.setText('Second?')
        kwargs = dict(choice=box.button(QMessageBox.No).text(),prompt=old['prompt'])
        with self.assertRaises(ValueError):
            api.call('dialog_choice',allow_actions=True,**kwargs)
        self.assertTrue(box.isVisible())
        kwargs['prompt'] = api.call('window_info',layer='dialog')['prompt']
        with self.assertRaises(PermissionError):
            api.call('dialog_choice',**kwargs)
        api.call('dialog_choice',allow_actions=True,**kwargs)
        self.assertEqual(box.result(),QMessageBox.No)
        self.assertFalse(box.isVisible())

    def test_actions_and_script_dialog_share_live_controls(self):
        w = self.w
        w.show()
        self.app.processEvents()
        api = w.reviewer_api

        def invoke(name, verb, value=None):
            return api.call('control', name=name, verb=verb, value=value, allow_actions=True)

        w.new_action = QAction('Local action', w)
        seen = []
        w.new_action.triggered.connect(lambda: seen.append('trigger'))
        invoke('new_action', 'trigger')
        w.options = QComboBox(w)
        w.options.addItems(['A', 'B'])
        w.options.activated.connect(seen.append)
        w.options.show()
        invoke('options', 'index', 1)
        self.assertEqual(seen, ['trigger', 1])
        self.assertIn('File', api.call('controls', query='script_btn')['script_btn']['tabs'])
        invoke('command_mode_tabs', 'index', w.command_mode_tabs.indexOf(w.file_tab_widget))
        invoke('script_btn', 'click')
        self.app.processEvents()
        try:
            self.assertFalse(w.script_dialog.isModal())
            self.assertIn('open_video_action', api.call('controls'))
            self.assertFalse(api.call('state')['script']['running'])
            invoke('script.ranges', 'text', '2-5')
            self.assertEqual(w.script_dialog.ranges.text(), '2-5')
            invoke('script.cancel_btn', 'click')
            self.assertIsNone(w.script_dialog)
        finally:
            if w.script_dialog:
                w.script_dialog.reject()

    def test_live_edit_revision_and_undo(self):
        w = self.w
        api = w.reviewer_api
        def state():
            return api.call('state')['revision']
        def edit(kind, **args):
            self.assertTrue(api.call('edit', allow_actions=True, kind=kind, revision=state(), **args))
        def rows():
            return api.call('annotations')['rows']
        uid = rows()[0]['_review_uid']
        revision = state()
        box = dict(x=39, y=40, w=5, h=8)
        with patch.object(w, 'prepare_for_annotation_edit', return_value=True), \
             patch.object(w, 'require_video_index', return_value=True), \
             patch.object(w, 'sync_video_to_frame'), patch.object(QMessageBox, 'critical', side_effect=AssertionError):
            edit('class', uid=uid, label='hornet')
            self.assertTrue(api.call('state')['unsaved'])
            self.assertEqual(sum(r['class'] == 'hornet' for r in rows()), 1)
            with self.assertRaises(ValueError):
                api.call('edit', kind='delete', uid=uid, revision=revision, allow_actions=True)
            edit('set_id', uid=uid, track_id=12)
            self.assertIn(12, [r['track_id'] for r in rows()])
            with self.assertRaises(ValueError):
                edit('set_id', uid=uid, track_id=2)
            edit('update_box', uid=uid, box=box)
            self.assertIn(39, [r['x'] for r in rows()])
            edit('delete', uid=uid)
            self.assertEqual(len(rows()), 1)
            api.call('undo', allow_actions=True)
            self.assertEqual(len(rows()), 2)
            api.call('redo', allow_actions=True)
            self.assertEqual(len(rows()), 1)
            edit('add', frame=5, track_id=12, label='bee', box=box)
            self.assertEqual(len(rows()), 2)
            self.assertEqual(api.call('annotations', start=1, end=10)['total'], 20)

    def test_canvas_coordinates_and_guards(self):
        w = self.w
        w.show()
        self.app.processEvents()
        api = w.reviewer_api
        w.canvas.overlay_frame_id = w.current_frame
        rev = api.call('state')['revision']
        def gesture(**params):
            api.call('canvas', allow_actions=True, revision=rev, **params)
        with self.assertRaises(ValueError):
            gesture(frame=2, points=[[45, 40]])
        with self.assertRaises(ValueError):
            gesture(frame=5, points=[[-1, -5]], space='widget')
        cursor = QCursor.pos()
        clicks = []
        w.canvas.mouseVideoClicked.connect(lambda *args: clicks.append(args))
        gesture(frame=5, points=[[115, 55]])
        self.assertEqual(len(clicks), 1)
        self.assertAlmostEqual(clicks[0][0], 115, delta=.5)
        self.assertAlmostEqual(clicks[0][1], 55, delta=.5)
        with patch.object(w.canvas, 'mouseMoveEvent') as move:
            gesture(frame=5, points=[[115, 55], [116, 57], [119, 58]], button='middle')
            self.assertEqual(move.call_count, 2)
            self.assertFalse(w.canvas._middle_drag)
        self.assertEqual(QCursor.pos(), cursor)

    def test_local_session_permissions_rotation_and_pending(self):
        w = self.w
        w.mcp_btn.click()
        dialog = w.mcp_dialog
        self.assertTrue(dialog.bridge.isListening())
        self.assertTrue(dialog.readonly.isChecked())
        first = self.session_config()
        self.assertNotIn(first, json.dumps(w.reviewer_api.call('controls')))
        self.run_client("""
from scripts.reviewer_mcp import request
import os
try:
    request('state', session=os.environ['AR_REVIEWER_SESSION'].split('.')[0] + '.wrong')
except RuntimeError as exc:
    assert 'Invalid Reviewer session' in str(exc), exc
else:
    raise AssertionError('Missing authentication')
for _ in range(25):
    assert request('state')['frame'] == 5
names = {t['name'] for t in request('tools')}
assert 'state' in names and not {'snapshot', 'control', 'edit'} & names
for name, args in [('snapshot', {}), ('seek', {'frame': 3, 'revision': request('state')['revision']}),
                   ('seek', {'allow_actions': True, 'frame': 3})]:
    try:
        request(name, **args)
    except RuntimeError:
        continue
    raise AssertionError(name)
""", first)
        dialog.off.click()
        dialog.actions.click()
        second = self.session_config()
        dialog.readonly.click()
        self.run_client("""
from scripts.reviewer_mcp import request
assert len(request('tools')) == 12
try:
    request('seek', frame=1, revision=request('state')['revision'])
except RuntimeError:
    pass
else:
    raise AssertionError("Write allowed after downgrade")
""", second)
        dialog.actions.click()
        self.assertEqual(second, self.session_config())
        self.assertNotEqual(first, second)
        w.open_test = QPushButton('Test', w)
        def nested():
            child = QDialog(w)
            QTimer.singleShot(500, child.reject)
            child.exec()
        w.open_test.clicked.connect(nested)
        w.show()
        w.open_test.show()
        self.run_client("""
from scripts.reviewer_mcp import request
try:
    request('state', session=%r)
except ConnectionError:
    pass
else:
    raise AssertionError('Old session is still active')
assert request('control', name='open_test', verb='click', revision=request('state')['revision'])['status'] == 'pending'
""" % first, second)
        dialog.off.click()
        self.assertFalse(dialog.actions.isChecked())
        self.assertFalse(dialog.config.toPlainText())

    def test_discovery_requires_fresh_revision_after_restart(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        dialog = self.w.mcp_dialog
        with TemporaryDirectory() as tmp:
            file = dialog.bridge.profile = Path(tmp, 'discovery.json')
            dialog.bridge.publish()
            init = """
from scripts.reviewer_mcp import request
import os, json
os.environ['AR_REVIEWER_DISCOVERY'] = %r
""" % str(file)
            before = json.loads(self.run_client(init + """
s = request('state')
assert s['mcp_access'] == 'read_only'
from scripts.reviewer_mcp import _profile
for tool in _profile()['tools']:
    schema = tool['inputSchema']['properties'].get('revision')
    if schema is not None:
        assert schema['minItems'] == schema['maxItems'] == len(s['revision']) == 4
print(json.dumps(s['revision']))
""", ''))
            dialog.off.click()
            dialog.actions.click()
            with patch.object(self.w, 'seek_frame') as seek:
                self.run_client(init + """
s = request('state')
assert s['mcp_access'] == 'read_write'
old = %r
assert old[:-1] == s['revision'][:-1]
try:
    request('seek', frame=2, revision=old)
except ValueError as e:
    assert 'session changed' in str(e)
else:
    raise AssertionError('Stale request crossed sessions')
request('seek', frame=4, revision=s['revision'])
""" % before, '')
                seek.assert_called_once_with(4, preserve_playback=False)
            dialog.off.click()

    @unittest.skipUnless(importlib.util.find_spec('mcp'), 'Install the optional MCP SDK for stdio tests')
    def test_official_stdio_client(self):
        w = self.w
        w.mcp_btn.click()
        dialog = w.mcp_dialog
        dialog.actions.click()
        with (patch.object(w, 'seek_frame') as seek,
              patch.object(w, 'prepare_for_annotation_edit', return_value=True),
              patch.object(w, 'require_video_index', return_value=True), patch.object(w, 'sync_video_to_frame')):
            self.run_client("""
import asyncio, json, os, sys
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
async def check():
    params = StdioServerParameters(command=sys.executable, args=['-B', 'scripts/reviewer_mcp.py'],
        env={'AR_REVIEWER_SESSION':os.environ['AR_REVIEWER_SESSION'], 'PYTHONUTF8':'1'})
    async with stdio_client(params) as pipes, ClientSession(*pipes) as session:
        await session.initialize()
        tools = (await session.list_tools()).tools
        names = {t.name for t in tools}
        assert len(names) == len(tools)
        actions = {t.name for t in tools if 'revision' in t.inputSchema['required']}
        assert actions == {'control', 'open_file', 'save_as', 'canvas', 'edit', 'edit_range',
                           'seek', 'select', 'update_box', 'undo', 'redo', 'playback',
                           'tracking', 'trajectory', 'shortcut', 'batch', 'camera', 'events',
                           'scale', 'inference', 'cancel_job', 'export_video', 'dialog_choice',
                           'source_edit', 'build_indexes', 'roi'}
        assert names - actions == {'jobs', 'scene', 'state', 'annotations', 'history', 'trajectory_state',
                                   'project', 'controls', 'table', 'items', 'image', 'window_info'}
        assert {'state', 'annotations', 'project', 'controls', 'canvas', 'edit', 'image'} <= names
        assert 'snapshot' not in names
        assert {'items','history','save_as'} <= names
        async def result(operation, **args):
            reply = await session.call_tool(operation, args)
            assert not reply.isError, reply
            return json.loads(reply.content[-1].text)
        rev = (await result('state'))['revision']
        assert (await result('annotations'))['total'] == 2
        assert (await result('annotations', track_id=1))['total'] == 1
        assert (await result('history'))['total'] == 0
        assert 'items' in await result('items', name='filter.rows.tree')
        assert (await session.call_tool('save_as', {'path':'relative.sqlite','revision':rev})).isError
        assert (await result('controls', query='script_btn'))['script_btn']
        assert 'camera' in await result('project')
        assert (await result('scene', track_id=1))['total'] == 1
        assert not (await result('trajectory_state'))['preview']
        assert 'rows' in await result('table', name='camera_motion_table', limit=1)
        for tool in tools:
            if tool.name in actions:
                args = {key: {'integer': 1, 'array': [], 'string': 'unknown', 'boolean': False,
                              'object': {}}[tool.inputSchema['properties'][key]['type']]
                        for key in tool.inputSchema['required']}
                if 'box' in args:
                    args['box'] = dict(x=10, y=10, w=2, h=2)
                if 'operations' in args:
                    args['operations'] = [dict(kind='delete', track_id=1, start=1, end=1)]
                args['revision'] = [-1, -1, -1]
                refusal = await session.call_tool(tool.name, args)
                assert refusal.isError and 'project changed' in refusal.content[0].text, refusal
        image = await session.call_tool('image', {})
        assert image.content[0].data.startswith('iVBOR')
        assert (await session.call_tool('seek', {'frame':2, 'revision':[0]})).isError
        await result('seek', frame=4, revision=rev)
        data = await result('batch', operations=[dict(kind='delete', track_id=1, start=1, end=2)],
                            revision=(await result('state'))['revision'])
        assert data['result']['checks'][0]['verified'], data
        assert not (await result('scene', frame=1, track_id=1))['boxes']
        await result('undo', revision=(await result('state'))['revision'])
        assert (await result('scene', frame=1, track_id=1))['total'] == 1
asyncio.run(check())
""", self.session_config())
            seek.assert_called_once_with(4, preserve_playback=False)
