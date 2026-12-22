"""An on-demand stdio app-server owned by one Assistant dock."""
import json
import tempfile

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QTimer, Signal

from app.i18n import tr


def transport_options(https_only):
    if not https_only:
        return []
    return ['-c', 'model_provider="reviewer_https"', '-c',
            'model_providers.reviewer_https={name="OpenAI",wire_api="responses",'
            'requires_openai_auth=true,supports_websockets=false}']


def server_command(path, https_only):
    args = ['app-server', '--listen', 'stdio://', '-c', 'features.shell_tool=false',
            '-c', 'features.apps=false', '-c', 'web_search="disabled"', '-c', 'features.plugins=false',
            '-c', 'features.hooks=false', '-c', 'features.multi_agent=false', '-c', 'project_doc_max_bytes=0']
    return path, args + transport_options(https_only)


class CodexServer(QObject):
    models = Signal(dict)
    sent = Signal(int)
    changed = Signal()
    reply = Signal(str)
    failed = Signal(str)
    phase = Signal(str)
    trace = Signal(str)

    def __init__(self, parent):
        super().__init__(parent)
        self.idle = QTimer(self)
        self.idle.setSingleShot(True)
        self.idle.setInterval(120_000)
        self.idle.timeout.connect(self.close)
        self.process = self.temp = None
        self.thread = ''
        self.sequence = 0
        self.busy = False
        self.listing = False

    def close(self):
        self.idle.stop()
        p, self.process = self.process, None
        self.busy = self.listing = False
        self.thread = ''
        self.buffer = bytearray()
        self.messages = []
        if p:
            p.closeWriteChannel()
            if p.state() != QProcess.NotRunning and not p.waitForFinished(300):
                p.kill()
                p.waitForFinished(1000)
            p.deleteLater()
            self.changed.emit()
        if self.temp:
            self.temp.cleanup()
            self.temp = None

    def _fail(self, message):
        active = self.busy
        self.close()
        if active:
            self.failed.emit(message)

    def list_models(self, program):
        self.close()
        self.busy = self.listing = True
        self.launch(program, False)

    def request(self, program, model, messages, https_only, save, resume_id, effort=''):
        self.effort = effort
        self.idle.stop()
        self.model, self.messages = model, messages
        self.save, self.resume_id = save, resume_id
        self.busy = True
        self.answer = self.turn_id = ''
        if self.process:
            self._turn()
            return
        # Persistent threads must use a provider the desktop app also knows.
        self.launch(program, https_only and not save)

    def launch(self, program, https_only):
        self.temp = tempfile.TemporaryDirectory(prefix='reviewer-codex-', ignore_cleanup_errors=True)
        self.buffer = bytearray()
        p = self.process = QProcess(self)
        p.setWorkingDirectory(self.temp.name)
        env = QProcessEnvironment.systemEnvironment()
        for name in ('AR_REVIEWER_SESSION', 'CODEX_THREAD_ID'):
            env.remove(name)
        p.setProcessEnvironment(env)
        p.setStandardErrorFile(QProcess.nullDevice())
        # The app-server requires a string here even for an unversioned client.
        p.started.connect(lambda: self._send('initialize', dict(clientInfo=dict(
            name='annotation_reviewer', version=''))) if self.process is p else None)
        p.readyReadStandardOutput.connect(lambda: self._read(p))
        p.errorOccurred.connect(lambda *_: self._fail(tr('Client failed') + ' · ' + p.errorString())
                               if self.process is p else None)
        p.finished.connect(lambda *_: self._fail(tr('Codex server stopped. Check installation and sign-in.'))
                           if self.process is p else None)
        p.start(*server_command(program, https_only))
        self.changed.emit()

    def _write(self, data):
        self.process.write(json.dumps(data, ensure_ascii=False, separators=(',', ':')).encode() + b'\n')

    def _send(self, method, params):
        self.sequence += 1
        self.awaiting = method
        self._write(dict(id=self.sequence, method=method, params=params))

    def _open_thread(self):
        params = dict(cwd=self.temp.name, sandbox='read-only', approvalPolicy='never',
                      config=self.tool_limits, developerInstructions=self.messages[0]['content'])
        if self.save:
            params['modelProvider'] = 'openai'
        if self.model:
            params['model'] = self.model
        if self.resume_id:
            self._send('thread/resume', dict(params, threadId=self.resume_id, excludeTurns=True))
        else:
            self._send('thread/start', dict(params, ephemeral=not self.save))

    def _turn(self, *, seed=False):
        parts = []
        if seed and len(self.messages) > 2:
            for msg in self.messages[1:-1]:
                content = msg['content']
                if isinstance(content, list):
                    parts.append(dict(type='image', url=content[1]['image_url']['url']))
                    content = content[0]['text']
                parts.append(dict(type='text', text='Prior ' + msg['role'] + ': ' + content + '\n'))
        content = self.messages[-1]['content']
        if isinstance(content, list):
            parts.append(dict(type='text', text=content[0]['text']))
            parts.append(dict(type='image', url=content[1]['image_url']['url']))
        else:
            parts.append(dict(type='text', text=content))
        size = sum(len(item.get('text', '')) for item in parts)
        if self.awaiting in ('thread/start', 'thread/resume'):
            size += len(self.messages[0]['content'])
        self.sent.emit(size)
        self.messages = []
        self.phase.emit(tr('Thinking…'))
        params = dict(threadId=self.thread, input=parts)
        if self.effort:
            params['effort'] = self.effort
        self._send('turn/start', params)

    def _read(self, p):
        if self.process is not p:
            return
        self.buffer.extend(p.readAllStandardOutput().data())
        try:
            while self.process is p and b'\n' in self.buffer:
                line, _, self.buffer = self.buffer.partition(b'\n')
                if line.strip():
                    self._event(json.loads(line))
            if len(self.buffer) > 16 * 1024 * 1024:
                self._fail(tr('Invalid model reply.'))
        except (KeyError, TypeError, ValueError, AttributeError):
            self._fail(tr('Invalid model reply.'))

    def _event(self, event):
        method = event.get('method')
        if method and 'id' in event:
            # No out-of-band filesystem, tool or approval requests from the CLI.
            self._write(dict(id=event['id'], error=dict(code=-32601, message='Unsupported request')))
            return
        if not self.busy:
            return
        if not method:
            if event.get('id') != self.sequence:
                return
            if 'error' in event:
                if self.awaiting == 'thread/resume':
                    self.resume_id = ''
                    self.trace.emit(tr('Previous thread unavailable. Using recent chat.'))
                    self._open_thread()
                    return
                self._fail(self.awaiting + ' · ' + str(event['error']['message'])[:400])
                return
            if self.awaiting == 'initialize':
                self._write(dict(method='initialized'))
                if self.listing:
                    self.found = {}
                    self._send('model/list', dict(limit=100, includeHidden=False))
                else:
                    self._send('config/read', {})
            elif self.awaiting == 'model/list':
                result = event['result']
                for item in result['data']:
                    self.found[item['model']] = [opt['reasoningEffort'] for opt in item['supportedReasoningEfforts']]
                if result.get('nextCursor'):
                    self._send('model/list', dict(cursor=result['nextCursor'], limit=100, includeHidden=False))
                else:
                    self.close()
                    self.models.emit(self.found)
            elif self.awaiting == 'config/read':
                # An empty override table merges with user MCP entries. Disable each one
                # in this thread so a configured external client cannot bypass dock permissions.
                names = event['result']['config'].get('mcp_servers') or {}
                self.tool_limits = {'mcp_servers': {name: {'enabled': False} for name in names}}
                self._open_thread()
            elif self.awaiting in ('thread/start', 'thread/resume'):
                self.thread = event['result']['thread']['id']
                model = event['result'].get('model')
                if model:
                    self.trace.emit(tr('Codex thread model') + ' · ' + model)
                self._turn(seed=self.awaiting == 'thread/start')
            elif self.awaiting == 'turn/start':
                self.turn_id = event['result']['turn']['id']
            return
        args = event.get('params', {})
        if not self.thread or args.get('threadId') != self.thread:
            return
        if self.turn_id and args.get('turnId', self.turn_id) != self.turn_id:
            return
        if method == 'model/rerouted':
            self.trace.emit(tr('Codex model rerouted') + f" · {args['fromModel']} → {args['toModel']}")
        elif method == 'item/agentMessage/delta':
            self.phase.emit(tr('Receiving reply…'))
        elif method == 'item/completed':
            item = args['item']
            if item['type'] == 'agentMessage' and item.get('phase') != 'commentary':
                self.answer = item['text']
        elif method == 'turn/completed':
            turn = args['turn']
            if self.turn_id and turn['id'] != self.turn_id:
                return
            if turn['status'] != 'completed':
                error = (turn.get('error') or {}).get('message', tr('Client failed'))
                self._fail(str(error)[:400])
                return
            self.busy = False
            self.idle.start()
            self.reply.emit(self.answer)
