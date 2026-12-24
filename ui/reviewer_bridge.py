"""Opt-in Reviewer session. Only the separate stdio adapter imports the MCP SDK."""
import base64
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import tempfile

from PySide6.QtCore import QLockFile, QStandardPaths, Qt, QTimer, Signal
from PySide6.QtNetwork import QLocalServer
from PySide6.QtWidgets import QApplication, QHBoxLayout, QVBoxLayout
from shiboken6 import isValid

from app.i18n import tr
from ui.widgets import QRadioButton, QDialog, QLabel, QPlainTextEdit, QPushButton


def _json_value(value):
    if isinstance(value, set):
        return sorted(value, key=str)
    if hasattr(value, 'tolist'):
        return value.tolist()
    return str(value)


def discovery_file(settings_path):
    """One user-private registration per Reviewer preferences file."""
    root = QStandardPaths.writableLocation(QStandardPaths.GenericDataLocation)
    identity = os.path.normcase(os.path.abspath(settings_path))
    name = hashlib.sha256(os.fsencode(identity)).hexdigest()[:24]
    return Path(root or Path.home()) / 'AnnotationReviewer' / 'mcp' / (name + '.json')


class ReviewerBridge(QLocalServer):
    """One local socket per request. Closing or restarting invalidates the old address."""
    authenticated = Signal()
    MAX_REQUEST = 1024 * 1024

    def __init__(self, api):
        super().__init__(api)
        self.api = api
        self.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self.newConnection.connect(self._accept)
        self._clients = set()
        self._token = ''
        self._actions = False
        self.profile = discovery_file(api.parent().settings.fileName())
        self._lock = None

    def publish(self):
        """Register only on explicit setup. Never replace another live window."""
        self.profile.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not self._lock:
            lock = QLockFile(str(self.profile) + '.lock')
            lock.setStaleLockTime(0)
            if not lock.tryLock(0):
                raise RuntimeError(tr('Another window owns automatic MCP access. Use its session or copy the temporary configuration.'))
            self._lock = lock
        try:
            self._publish(self.serverName() + '.' + self._token)
        except OSError:
            self._release()
            raise

    def _publish(self, session):
        # Keep schemas available if the MCP client starts before the GUI.
        data = dict(session=session, tools=self.api.tools(True))
        temp = tempfile.NamedTemporaryFile(dir=self.profile.parent, delete=False, mode='w', encoding='utf8')
        try:
            with temp:
                json.dump(data, temp, separators=(',', ':'))
            os.replace(temp.name, self.profile)
        finally:
            Path(temp.name).unlink(missing_ok=True)

    def _release(self):
        self._lock.unlock()
        self._lock = None

    def start(self, allow_actions=False):
        if self.isListening():
            raise RuntimeError('Stop the existing session first.')
        if not self.listen('ar-' + secrets.token_hex(12)):
            raise RuntimeError(self.errorString())
        self._actions = allow_actions
        self._token = secrets.token_hex(24)
        return self.serverName() + '.' + self._token

    def stop(self):
        self._actions = False
        self._token = ''
        self.close()
        if self._lock:
            try:
                self._publish('')
            except OSError:
                # The previous pipe is already closed, so its token cannot grant access.
                pass
            finally:
                self._release()
        clients, self._clients = self._clients, set()
        for client in clients:
            if isValid(client):
                client.abort()

    def _accept(self):
        while self.hasPendingConnections():
            client = self.nextPendingConnection()
            client.setReadBufferSize(self.MAX_REQUEST + 1)
            self._clients.add(client)
            client.disconnected.connect(lambda c=client: self._clients.discard(c))
            client.disconnected.connect(client.deleteLater)
            timeout = QTimer(client)
            timeout.setSingleShot(True)
            timeout.timeout.connect(client.abort)
            timeout.start(30000)
            # A modal edit can send "pending" and dispose of its socket before
            # returning. Leave the native readyRead stack before entering that loop.
            dispatch = lambda c=client, t=timeout: self._read(c, t)
            client.readyRead.connect(dispatch, Qt.ConnectionType.QueuedConnection)
            if client.bytesAvailable():
                QTimer.singleShot(0, self, dispatch)

    def _read(self, client, timeout):
        if not isValid(client) or client not in self._clients or client.property('handled'):
            return
        if client.bytesAvailable() > self.MAX_REQUEST:
            client.abort()
            return
        if not client.canReadLine():
            return
        client.setProperty('handled', True)
        timeout.stop()
        sent = False

        def reply(**payload):
            nonlocal sent
            if sent or not isValid(client) or client not in self._clients:
                return
            data = json.dumps(payload, default=_json_value, allow_nan=False).encode() + b'\n'
            sent = True
            client.write(data)
            client.disconnectFromServer()

        # A slot may enter a nested dialog loop. Report pending instead of blocking
        # the client until a human closes the dialog. Never re-dispatch the action.
        pending = QTimer(self)
        pending.setSingleShot(True)
        def check_pending():
            # A large edit runs its own event loop. Wait for the actual result unless
            # a dialog needs a response. Keep below the client's 30-second deadline.
            if (pending.interval() == 150 and name in ('edit', 'update_box', 'edit_range', 'batch', 'undo', 'redo')
                    and not QApplication.activeModalWidget()):
                pending.start(15000)
                return
            reply(result={'status': 'pending', 'check': 'state'})

        pending.timeout.connect(check_pending)
        try:
            request = json.loads(bytes(client.readLine()))
            token = request.get('token')
            if not self._token or not isinstance(token, str) or not secrets.compare_digest(self._token, token):
                raise PermissionError('Invalid Reviewer session.')
            self.authenticated.emit()
            name, args = request['operation'], request.get('arguments', {})
            if name == 'tools':
                reply(result=self.api.tools(self._actions))
                return
            if name == 'snapshot' or not isinstance(args, dict) or 'allow_actions' in args:
                raise PermissionError('Not available over this connection.')
            action = name in self.api.capabilities()['actions']
            if action:
                if not self._actions or 'revision' not in args:
                    raise PermissionError('Actions require local permission and a current revision.')
                pending.start(150)
            result = self.api.call(name, allow_actions=self._actions, **args)
            if name == 'state':
                result['mcp_access'] = 'read_write' if self._actions else 'read_only'
            if name == 'image':
                key = args.get('format', 'png')
                result[key] = base64.b64encode(result[key]).decode('ascii')
            if action:
                result = dict(result=result, revision=self.api.revision())
            reply(result=result)
        except Exception as exc:
            reply(error=f'{type(exc).__name__}: {exc}')
        finally:
            pending.stop()
            pending.deleteLater()


class MCPDialog(QDialog):
    def __init__(self, window):
        super().__init__(window)
        self.setProperty('reviewerPrivate', True)
        self.setWindowTitle(tr('Local MCP access'))
        self.resize(565, 360)
        self.bridge = ReviewerBridge(window.reviewer_api)
        self.indicator = window.mcp_status
        self.bridge.authenticated.connect(self._activity)
        layout = QVBoxLayout(self)
        info = QLabel(tr('Trusted clients can read this window, including unsaved annotations and file paths. '
                         'Actions can change projects and write files. Keep the session configuration private.'))
        info.setWordWrap(True)
        layout.addWidget(info)
        tip = QLabel(tr('Copy Codex TOML once for automatic reconnection. JSON below is temporary. Changes apply to all connected clients immediately. Each startup begins read only when enabled.'))
        tip.setWordWrap(True)
        layout.addWidget(tip)
        modes = QHBoxLayout()
        self.off = QRadioButton(tr('Disabled'))
        self.readonly = QRadioButton(tr('Read only'))
        self.actions = QRadioButton(tr('Read and write'))
        for mode in (self.off, self.readonly, self.actions):
            modes.addWidget(mode)
            mode.clicked.connect(self.change_access)
        layout.addLayout(modes)
        self.status = QLabel()
        layout.addWidget(self.status)
        self.config = QPlainTextEdit()
        self.config.setReadOnly(True)
        self.config.setPlaceholderText(tr('Start a session, then copy the configuration to your MCP client. Requires uv or a Python environment with the MCP SDK and PySide6.'))
        layout.addWidget(self.config)
        row = QHBoxLayout()
        self.copy = QPushButton(tr('Copy configuration'))
        self.toml = QPushButton(tr('Copy Codex TOML'))
        self.toml.clicked.connect(self.copy_toml)
        self.show_tools = QPushButton(tr('Tools'))
        self.show_tools.setCheckable(True)
        self.catalogue = QPlainTextEdit()
        self.catalogue.setReadOnly(True)
        self.catalogue.hide()
        self.show_tools.toggled.connect(self.catalogue.setVisible)
        hide = QPushButton(tr('Hide'))
        self.copy.clicked.connect(lambda: QApplication.clipboard().setText(self.config.toPlainText()))
        hide.clicked.connect(self.hide)
        for btn in (self.copy, self.toml, self.show_tools, hide):
            btn.setAutoDefault(False)
            row.addWidget(btn)
        layout.addLayout(row)
        layout.addWidget(self.catalogue)
        self.refresh()

    def _activity(self):
        mode = tr('Actions enabled') if self.bridge._actions else tr('Read only')
        self.indicator.setText(mode + ' · ' + datetime.now().strftime('%H:%M:%S'))
        self.indicator.setToolTip(self.status.text())

    def change_access(self):
        self.set_access(not self.off.isChecked(), self.actions.isChecked())

    def copy_toml(self):
        try:
            self.bridge.publish()
        except (RuntimeError, OSError) as exc:
            self.status.setText(str(exc))
            return
        entry = json.loads(self.config.toPlainText())['mcpServers']['reviewer']
        lines = ['[mcp_servers.reviewer]', 'command = ' + json.dumps(entry['command'], ensure_ascii=False),
                 'args = ' + json.dumps(entry['args'], ensure_ascii=False), '', '[mcp_servers.reviewer.env]',
                 'AR_REVIEWER_DISCOVERY = ' + json.dumps(str(self.bridge.profile), ensure_ascii=False)]
        QApplication.clipboard().setText('\n'.join(lines) + '\n')

    def refresh(self):
        active = self.bridge.isListening()
        self.indicator.setToolTip('')
        self.toml.setEnabled(active)
        (self.off if not active else self.actions if self.bridge._actions else self.readonly).setChecked(True)
        self.copy.setEnabled(active)
        tools = self.bridge.api.tools(True)
        available = len(self.bridge.api.tools(self.bridge._actions)) if active else 0
        self.show_tools.setText(tr('Tools') + f' ({available}/{len(tools)})')
        actions = self.bridge.api.capabilities()['actions']
        lines = []
        for tool in tools:
            schema = tool['inputSchema']
            params = ', '.join(p if p in schema['required'] else p + '?' for p in schema['properties'])
            mode = tr('Action') if tool['name'] in actions else tr('Read only')
            lines.append(f"{mode} · {tool['name']}({params})\n{tool['description']}")
        self.catalogue.setPlainText('\n\n'.join(lines))
        if active:
            mode = tr('Actions enabled') if self.actions.isChecked() else tr('Read only')
            self.indicator.setText(tr('Listening') + ' · ' + mode)
            self.status.setText(mode + ' · ' + tr('Hiding this window keeps the session active.'))
        else:
            self.config.clear()
            self.status.setText(tr('Disconnected'))
            self.indicator.setText(self.status.text())

    def set_access(self, enabled, writable=False):
        if not enabled:
            self.bridge.stop()
        elif self.bridge.isListening():
            self.bridge._actions = writable
        else:
            try:
                session = self.bridge.start(writable)
            except RuntimeError as exc:
                self.refresh()
                self.indicator.setText(tr("Connection failed"))
                self.status.setText(str(exc))
                return
            script = Path(__file__).resolve().parents[1] / 'scripts' / 'reviewer_mcp.py'
            entry = dict(command=shutil.which('uv') or 'uv', args=['run', '--script', str(script)],
                         env={'AR_REVIEWER_SESSION': session})
            self.config.setPlainText(json.dumps({'mcpServers': {'reviewer': entry}}, indent=2, ensure_ascii=False))
            if self.bridge.profile.is_file():
                try:
                    self.bridge.publish()
                except (RuntimeError, OSError) as exc:
                    self.refresh()
                    self.status.setText(str(exc))
                    return
        self.refresh()


def set_mcp_enabled(window, enabled):
    if enabled and window.mcp_dialog is None:
        window.mcp_dialog = MCPDialog(window)
    dialog = window.mcp_dialog
    if dialog and dialog.bridge.isListening() != bool(enabled):
        dialog.set_access(enabled)


def show_mcp_dialog(window):
    if window.mcp_dialog is None:
        window.mcp_dialog = MCPDialog(window)
    window.mcp_dialog.show()
    window.mcp_dialog.raise_()
