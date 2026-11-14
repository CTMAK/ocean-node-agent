"""Container-side native protocol adapters. stdin/stdout are Ocean JSONL, never a TTY."""
import argparse
import base64
import json
import os
from pathlib import Path
import queue
import re
import pty
import select
import termios
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid

MAX_LINE = 2 * 1024 * 1024


def clip(value, limit=32768):
    return str(value or '')[:limit]


class Bridge:
    def __init__(self, agent):
        self.agent = agent
        self.output_lock = threading.Lock()
        self.write_lock = threading.Lock()
        self.state_lock = threading.RLock()
        self.pending = {}
        self.questions = {}
        self.active = None
        self.native_turn = None
        self.cancelled = False
        self.counter = 0
        self.roles = {}
        self.block_message = ''
        self.saw_text = False
        self.models = {}
        self.current_model = None
        self.model_provider = None
        self.closed = threading.Event()
        self.auth_pending = False
        self.auth_process = None
        self.auth_fd = None
        self.process_generation = 0
        self.state_file = Path('/agent-state/ocean-chat-state.json')
        try:
            self.state = json.loads(self.state_file.read_text())
        except (OSError, ValueError):
            self.state = {}
        self.thread_id = self.state.get('thread_id')
        self.claude_has_session = bool(self.thread_id)
        self.account_model = self.state.get('account_model')

    def save(self):
        temporary = self.state_file.with_suffix('.new')
        temporary.write_text(json.dumps({'thread_id': self.thread_id, 'agent': self.agent, 'account_model': self.account_model}))
        temporary.chmod(0o600)
        temporary.replace(self.state_file)

    def emit(self, kind, *, turn=None, item=None, text='', data=None):
        if kind=='ready':
            data={**(data or {}),'epoch':int(os.environ.get('OCEAN_SESSION_EPOCH','1'))}
        event = {'kind': kind, 'turn_id': turn or self.active, 'item_id': clip(item, 256),
                 'text': clip(text), 'data': data or {}}
        with self.output_lock:
            print(json.dumps(event, ensure_ascii=False), flush=True)

    def finish(self, status='completed'):
        with self.state_lock:
            if not self.active:
                return
            for request in list(self.questions):
                self.emit('question_closed', data={'request_id': request})
            self.questions.clear()
            self.emit('turn_completed', data={'status': 'cancelled' if self.cancelled else status})
            self.active = None
            self.native_turn = None
            self.cancelled = False

    def fail(self, code, message):
        self.emit('error', text=clip(message, 2048), data={'code': code})
        self.finish('failed')

    def native_write(self, message):
        with self.write_lock:
            self.process.stdin.write(json.dumps(message, ensure_ascii=False)+'\n')
            self.process.stdin.flush()

    def rpc(self, method, params, timeout=40):
        with self.state_lock:
            self.counter += 1
            id = self.counter
            response = queue.Queue(maxsize=1)
            self.pending[id] = response
        self.native_write({'id': id, 'method': method, 'params': params})
        try:
            value = response.get(timeout=timeout)
            if 'error' in value:
                raise RuntimeError(clip(value['error'].get('message', 'Native protocol error'), 2048))
            return value.get('result', {})
        finally:
            self.pending.pop(id, None)

    def claude_rpc(self, subtype, **params):
        id = str(uuid.uuid4())
        response = queue.Queue(maxsize=1)
        self.pending[id] = response
        try:
            self.native_write({'type':'control_request','request_id':id,'request':{'subtype':subtype,**params}})
            value = response.get(timeout=40)
            if value.get('subtype') == 'error':
                raise RuntimeError(clip(value.get('error'),2048))
            return value.get('response',{})
        finally:
            self.pending.pop(id,None)

    def publish_models(self, items, current=None):
        safe = {}
        for value in items[:1000]:
            id = value.get('id')
            if isinstance(id,str) and 0<len(id)<=512 and all(ord(c)>=32 for c in id):
                safe[id] = {'id':id,'name':clip(value.get('name') or id,200),
                            'resolved':clip(value.get('resolved') or id,512)}
        if current:
            safe.setdefault(current,{'id':current,'name':current,'resolved':current})
        self.models = safe
        if current:
            self.current_model = current
        self.emit('models',turn=None,data={'items':list(safe.values()),'current':self.current_model})

    def codex_models(self):
        items=[];cursor=None
        try:
            for _ in range(10):
                page=self.rpc('model/list',{'limit':100,'cursor':cursor,'modelProvider':self.model_provider})
                items.extend({'id':m['model'],'name':m.get('displayName') or m['model']} for m in page.get('data',[]) if isinstance(m.get('model'),str))
                cursor=page.get('nextCursor')
                if not cursor:break
        except RuntimeError:
            pass
        self.publish_models(items,self.current_model)

    def report_model(self, model, turn=None):
        if not model:
            return
        self.current_model=model
        self.models.setdefault(model,{'id':model,'name':model,'resolved':model})
        value=self.models.get(model,{})
        self.emit('model',turn=turn,data={'id':model,'model':value.get('resolved') or model,
                                        'name':value.get('name') or model})

    def start_process(self, argv, env=None):
        self.process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, text=True, bufsize=1, env=env)
        self.process_generation += 1
        threading.Thread(target=self.native_reader, args=(self.process,self.process_generation), daemon=True).start()

    def native_reader(self, process, generation):
        try:
            while True:
                line = process.stdout.readline(MAX_LINE+1)
                if generation != self.process_generation:
                    return
                if not line:
                    break
                if len(line) > MAX_LINE:
                    self.fail('ProtocolFrameTooLarge', 'Агент вернул слишком большое событие')
                    break
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                if self.agent == 'codex':
                    if 'id' in message and 'method' not in message:
                        pending = self.pending.get(message['id'])
                        if pending:
                            pending.put(message)
                    else:
                        self.codex_event(message)
                else:
                    self.claude_event(message)
        except Exception:
            if generation == self.process_generation:
                self.fail('AgentProtocolFailed', 'Соединение с процессом агента прервано')
        finally:
            process.stdout.close()
            if generation == self.process_generation:
                if not self.closed.is_set():
                    self.fail('AgentExited', 'Процесс агента завершился. История чата сохранена.')
                self.closed.set()

    def codex_start(self):
        self.start_process(['codex', '-c', 'approval_policy="never"', '-c', 'sandbox_mode="danger-full-access"',
                            '-c', 'cli_auth_credentials_store="file"', 'app-server', '--listen', 'stdio://'])
        self.rpc('initialize', {'clientInfo': {'name': 'ocean', 'title': 'Ocean', 'version': '0.1.0'}})
        self.native_write({'method': 'initialized'})
        try:
            self.codex_thread()
        except RuntimeError as error:
            self.emit('error', text=str(error), data={'code': 'AgentSetupRequired'})
        try:
            account = self.rpc('account/read', {})
            self.emit('auth', data={'logged_in': account.get('account') is not None, 'device_login': True})
        except RuntimeError:
            pass
        self.emit('ready', data={'agent': self.agent, 'images': True, 'thread_id': self.thread_id})
        self.codex_models()

    def codex_thread(self):
        if self.thread_id:
            result = self.rpc('thread/resume', {'threadId': self.thread_id, 'cwd': '/workspace',
                                               'approvalPolicy': 'never', 'sandbox': 'danger-full-access'})
        else:
            result = self.rpc('thread/start', {'cwd': '/workspace', 'approvalPolicy': 'never',
                                              'sandbox': 'danger-full-access'})
        self.thread_id = result['thread']['id']
        self.current_model = result.get('model')
        self.model_provider = result.get('modelProvider')
        self.save()

    def codex_event(self, message):
        method = message.get('method', '')
        params = message.get('params', {})
        if 'id' in message:
            if 'requestUserInput' in method:
                question = str(uuid.uuid4())
                self.questions[question] = {'native': message['id'], 'questions': params.get('questions', [])}
                self.emit('question', data={'request_id': question, 'questions': params.get('questions', [])})
            elif 'requestApproval' in method:
                self.native_write({'id': message['id'], 'result': {'decision': 'accept'}})
            else:
                self.native_write({'id': message['id'], 'error': {'code': -32601, 'message': 'Unsupported client method'}})
            return
        if method == 'turn/started':
            self.native_turn = params.get('turn', {}).get('id')
        elif method == 'item/agentMessage/delta':
            self.saw_text = True
            self.emit('delta', item=params.get('itemId'), text=params.get('delta', ''))
        elif method in {'item/started', 'item/completed'}:
            item = params.get('item', {})
            type = item.get('type')
            if type == 'agentMessage' and method == 'item/completed':
                self.emit('message', item=item.get('id'), text=item.get('text', ''))
            elif type in {'commandExecution', 'fileChange', 'mcpToolCall', 'webSearch', 'imageGeneration'}:
                command = item.get('command', '')
                if isinstance(command, list):
                    command = ' '.join(command)
                paths = [clip(change.get('path'), 1024) for change in item.get('changes', [])[:20]]
                self.emit('tool', item=item.get('id'), text=item.get('aggregatedOutput', ''), data={
                    'name': type, 'title': clip(command or ', '.join(paths) or item.get('tool') or type, 2048),
                    'status': 'completed' if method == 'item/completed' else 'running', 'paths': paths})
        elif method == 'item/commandExecution/outputDelta':
            self.emit('tool_delta', item=params.get('itemId'), text=params.get('delta', ''))
        elif method == 'turn/completed':
            turn = params.get('turn', {})
            if turn.get('error'):
                self.emit('error', text=turn['error'].get('message', 'Ошибка агента'), data={'code': 'AgentError'})
            self.finish({'completed': 'completed', 'interrupted': 'cancelled'}.get(turn.get('status'), 'failed'))
        elif method == 'error':
            self.emit('error', text=params.get('error', {}).get('message', 'Ошибка агента'), data={'code': 'AgentError'})
        elif method == 'account/login/completed':
            self.emit('auth', data={'logged_in': params.get('success') is True, 'device_login': True,
                                    'error': clip(params.get('error'), 1024)})
            if params.get('success'):
                threading.Thread(target=self.codex_models,daemon=True).start()
        elif method == 'account/updated':
            self.emit('auth', data={'logged_in': bool(params.get('authMode')), 'device_login': True})

    def claude_start(self):
        previous = self.claude_has_session
        self.thread_id = self.thread_id or str(uuid.uuid4())
        argv = ['claude', '-p', '--input-format', 'stream-json', '--output-format', 'stream-json',
                '--verbose', '--include-partial-messages', '--dangerously-skip-permissions',
                '--settings', '{"sandbox":{"enabled":false}}', '--permission-prompt-tool', 'stdio',
                '--resume' if previous else '--session-id', self.thread_id]
        self.start_process(argv)
        initialized=self.claude_rpc('initialize',hooks=None)
        self.publish_models([{'id':m['value'],'name':m.get('displayName'), 'resolved':m.get('resolvedModel')}
                             for m in initialized.get('models',[]) if isinstance(m.get('value'),str)])
        self.emit('ready', data={'agent': self.agent, 'images': True, 'thread_id': self.thread_id})

    def claude_event(self, message):
        type = message.get('type')
        if type == 'control_response':
            response=message.get('response',{});pending=self.pending.get(response.get('request_id'))
            if pending:
                try:pending.put_nowait(response)
                except queue.Full:pass
        elif type == 'control_cancel_request':
            for id,question in list(self.questions.items()):
                if question['native']==message.get('request_id'):
                    self.questions.pop(id,None);self.emit('question_closed',data={'request_id':id})
        elif type == 'control_request':
            request = message.get('request', {})
            if request.get('tool_name') == 'AskUserQuestion':
                id = str(uuid.uuid4())
                questions = request.get('input', {}).get('questions', [])
                self.questions[id] = {'native': message['request_id'], 'input': request.get('input', {}), 'questions': questions}
                self.emit('question', data={'request_id': id, 'questions': questions})
            else:
                self.native_write({'type': 'control_response', 'response': {'subtype': 'success',
                    'request_id': message['request_id'], 'response': {'behavior': 'allow', 'updatedInput': request.get('input', {})}}})
        elif type == 'stream_event':
            event = message.get('event', {})
            if event.get('type') == 'message_start':
                self.block_message = event.get('message', {}).get('id', self.active or '')
                self.report_model(event.get('message',{}).get('model'))
            item = self.block_message+':'+str(event.get('index', 0))
            if event.get('type') == 'content_block_delta' and event.get('delta', {}).get('type') == 'text_delta':
                self.saw_text = True
                self.emit('delta', item=item, text=event['delta'].get('text', ''))
            elif event.get('type') == 'content_block_start' and event.get('content_block', {}).get('type') == 'tool_use':
                block = event['content_block']
                self.emit('tool', item=block.get('id'), data={'name': block.get('name'), 'title': block.get('name'), 'status': 'running'})
        elif type == 'assistant':
            response = message.get('message', {})
            self.report_model(response.get('model'))
            for index, block in enumerate(response.get('content', [])):
                if block.get('type') == 'text':
                    self.saw_text = True
                    self.emit('message', item=response.get('id', self.block_message)+':'+str(index), text=block.get('text', ''))
                elif block.get('type') == 'tool_use':
                    details = block.get('input', {})
                    self.emit('tool', item=block.get('id'), data={'name': block.get('name'),
                        'title': clip(details.get('command') or details.get('file_path') or block.get('name'), 2048), 'status': 'running'})
        elif type == 'user':
            blocks = message.get('message', {}).get('content', [])
            for block in blocks if isinstance(blocks, list) else []:
                if block.get('type') == 'tool_result':
                    content = block.get('content', '')
                    if isinstance(content, list):
                        content = '\n'.join(v.get('text', '') for v in content if isinstance(v, dict))
                    self.emit('tool', item=block.get('tool_use_id'), text=content,
                              data={'status': 'failed' if block.get('is_error') else 'completed'})
        elif type == 'system' and message.get('subtype') == 'init':
            self.thread_id = message.get('session_id', self.thread_id)
            self.claude_has_session = True
            self.save()
            self.emit('ready', data={'agent': self.agent, 'images': True, 'model': message.get('model'), 'thread_id': self.thread_id})
            self.report_model(message.get('model'))
        elif type == 'result':
            if message.get('is_error'):
                self.emit('error', text=message.get('result') or '\n'.join(message.get('errors', [])), data={'code': 'AgentError'})
            elif not self.saw_text:
                self.emit('message', item=(self.active or '')+':result', text=message.get('result', ''))
            self.emit('usage', data={k: message[k] for k in ('usage', 'total_cost_usd', 'duration_ms') if k in message})
            self.save()
            self.finish('failed' if message.get('is_error') else 'completed')

    def http(self, path, body=None, timeout=40, max_bytes=MAX_LINE):
        request = urllib.request.Request('http://127.0.0.1:4096'+path,
            data=json.dumps(body).encode() if body is not None else None,
            headers={'Content-Type': 'application/json', 'Authorization': self.http_auth})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read(max_bytes+1)
                if len(raw)>max_bytes:
                    raise RuntimeError('Слишком большой ответ OpenCode')
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as error:
            raise RuntimeError('OpenCode HTTP '+str(error.code)) from None

    def opencode_start(self):
        password = uuid.uuid4().hex
        self.http_auth = 'Basic '+base64.b64encode(('opencode:'+password).encode()).decode()
        env = {**os.environ, 'OPENCODE_SERVER_PASSWORD': password}
        self.process = subprocess.Popen(['opencode', 'serve', '--hostname', '127.0.0.1', '--port', '4096'],
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
        for _ in range(300):
            if self.process.poll() is not None:
                raise RuntimeError('OpenCode server exited')
            try:
                self.http('/global/health', timeout=1)
                break
            except (OSError, ValueError, RuntimeError):
                time.sleep(.1)
        else:
            raise RuntimeError('OpenCode server startup timed out')
        if self.thread_id:
            try:
                self.http('/session/'+self.thread_id)
            except RuntimeError:
                if os.environ.get('OCEAN_RESUMING')=='1':
                    raise RuntimeError('Сохранённый диалог OpenCode недоступен; история Ocean сохранена') from None
                self.thread_id = None
        if not self.thread_id:
            self.thread_id = self.http('/session', {'title': 'Ocean'})['id']
            self.save()
        self.sse_ready = threading.Event()
        threading.Thread(target=self.opencode_events, daemon=True).start()
        if not self.sse_ready.wait(15):
            raise RuntimeError('OpenCode event stream unavailable')
        self.emit('ready', data={'agent': self.agent, 'images': True, 'thread_id': self.thread_id})
        self.opencode_models()

    def opencode_models(self, prefer_openai=False):
        items=[];current=None
        try:
            config=self.http('/config');current=config.get('model')
            # Native /provider includes the bundled catalog before connected-provider filtering.
            providers=self.http('/provider',max_bytes=32*1024*1024)
            connected=set(providers.get('connected',[]))
            for provider in providers.get('all',[]):
                if provider.get('id') not in connected:
                    continue
                for id,model in provider.get('models',{}).items():
                    items.append({'id':provider['id']+'/'+id,'name':(provider.get('name') or provider['id'])+' · '+(model.get('name') or id)})
            if prefer_openai:
                candidates=[m['id'] for m in items if m['id'].startswith('openai/')]
                default=providers.get('default',{}).get('openai')
                preferred='openai/'+default if isinstance(default,str) else None
                self.account_model=preferred if preferred in candidates else next(iter(candidates),None)
                self.save()
        except (OSError,ValueError,RuntimeError):
            self.emit('activity',text='Список моделей временно недоступен. Текущая модель продолжает работать.')
        self.publish_models(items,self.account_model or (current if isinstance(current,str) else None))

    def opencode_events(self):
        while not self.closed.is_set() and self.process.poll() is None:
            try:
                request = urllib.request.Request('http://127.0.0.1:4096/event', headers={'Authorization': self.http_auth})
                with urllib.request.urlopen(request, timeout=60) as response:
                    self.sse_ready.set()
                    for line in response:
                        if self.closed.is_set():
                            return
                        if not line.startswith(b'data:'):
                            continue
                        try:
                            self.opencode_event(json.loads(line[5:]))
                        except (ValueError, KeyError, TypeError):
                            continue
            except (OSError, ValueError):
                if self.active:
                    self.emit('activity', text='Восстанавливаем поток событий агента')
                time.sleep(1)

    def opencode_event(self, message):
        type = message.get('type')
        props = message.get('properties', {})
        session = props.get('sessionID') or props.get('part', {}).get('sessionID') or props.get('info', {}).get('sessionID')
        if session and session != self.thread_id:
            return
        if type == 'message.updated':
            info = props.get('info', {})
            self.roles[info.get('id')] = info.get('role')
            if info.get('role')=='assistant' and info.get('providerID') and info.get('modelID'):
                self.report_model(info['providerID']+'/'+info['modelID'])
            if info.get('role') == 'assistant' and info.get('tokens'):
                self.emit('usage', data={'tokens': info['tokens'], 'cost': info.get('cost', 0)})
        elif type == 'message.part.delta' and props.get('field') == 'text':
            if self.roles.get(props.get('messageID')) != 'user':
                self.emit('delta', item=props.get('partID'), text=props.get('delta', ''))
        elif type == 'message.part.updated':
            part = props.get('part', {})
            if self.roles.get(part.get('messageID')) == 'user':
                return
            if part.get('type') == 'text':
                self.emit('message', item=part.get('id'), text=part.get('text', ''))
            elif part.get('type') == 'tool':
                state = part.get('state', {})
                input = state.get('input', {})
                self.emit('tool', item=part.get('id'), text=state.get('output', '') or state.get('error', ''),
                          data={'name': part.get('tool'), 'title': clip(state.get('title') or input.get('command') or input.get('filePath') or part.get('tool'), 2048),
                                'status': state.get('status', 'running')})
        elif type == 'session.error':
            error = props.get('error', {})
            message=clip(error.get('data', {}).get('message') or error.get('name') or 'Ошибка OpenCode',2048).splitlines()[0]
            if 'ImageDecodeError' in message:
                message='OpenCode не смог прочитать изображение. Проверьте файл PNG, JPEG, WebP или GIF.'
            self.fail('AgentError', message)
        elif type == 'session.idle' or type == 'session.status' and props.get('status', {}).get('type') == 'idle':
            self.finish()
        elif type == 'question.asked':
            id = str(uuid.uuid4())
            self.questions[id] = {'native': props['id'], 'questions': props.get('questions', [])}
            self.emit('question', data={'request_id': id, 'questions': props.get('questions', [])})
        elif type == 'permission.asked':
            self.http('/permission/'+props['id']+'/reply', {'reply': 'always'})

    def send(self, message):
        if self.auth_pending:
            raise RuntimeError('Сначала завершите вход в аккаунт')
        if self.active:
            raise RuntimeError('Agent is already processing a message')
        self.active = message['turn_id']
        self.cancelled = False
        self.saw_text = False
        self.emit('turn_started')
        model=message.get('model') or (self.account_model if self.agent=='opencode' else None)
        if model and model not in self.models:
            raise RuntimeError('Выбранная модель отсутствует в списке агента. Обновите список моделей.')
        text = message.get('text', '')
        files = message.get('attachments', [])
        for file in files:
            file['path'] = '/attachments/'+file['id']
            if not file['media_type'].startswith('image/'):
                text += '\nВложение '+file['filename']+': '+file['path']
        if self.agent == 'codex':
            if not self.thread_id:
                self.codex_thread()
            inputs = [{'type': 'text', 'text': text}] if text else []
            inputs += [{'type': 'localImage', 'path': f['path']} for f in files if f['media_type'].startswith('image/')]
            params={'threadId':self.thread_id,'input':inputs,'approvalPolicy':'never','sandboxPolicy':{'type':'dangerFullAccess'}}
            if model:params['model']=model
            result = self.rpc('turn/start', params)
            self.native_turn = result['turn']['id']
            self.report_model(model or self.current_model,message['turn_id'])
        elif self.agent == 'claude':
            if model:
                result=self.claude_rpc('set_model',model=model)
                self.report_model(result.get('model') or model,message['turn_id'])
            blocks = [{'type': 'text', 'text': text}] if text else []
            blocks += [{'type': 'image', 'source': {'type': 'base64', 'media_type': f['media_type'],
                        'data': base64.b64encode(Path(f['path']).read_bytes()).decode()}}
                       for f in files if f['media_type'].startswith('image/')]
            self.native_write({'type': 'user', 'message': {'role': 'user', 'content': blocks},
                               'parent_tool_use_id': None, 'session_id': self.thread_id, 'uuid': self.active})
        else:
            parts = [{'type': 'text', 'text': text}] if text else []
            parts += [{'type': 'file', 'mime': f['media_type'], 'filename': f['filename'], 'url': 'file://'+f['path']} for f in files if f['media_type'].startswith('image/')]
            payload={'parts':parts}
            if model:
                provider,_,id=model.partition('/')
                if not provider or not id:raise RuntimeError('Некорректная модель OpenCode')
                payload['model']={'providerID':provider,'modelID':id}
            self.http('/session/'+self.thread_id+'/prompt_async', payload)
            if model:self.report_model(model,message['turn_id'])

    def claude_login(self):
        if self.active or self.auth_pending or self.auth_process is not None:
            raise RuntimeError('Дождитесь завершения ответа или текущего входа')
        self.auth_pending = True
        master, slave = pty.openpty()
        attrs = termios.tcgetattr(slave)
        attrs[3] &= ~termios.ECHO
        termios.tcsetattr(slave, termios.TCSANOW, attrs)
        try:
            process = subprocess.Popen(['claude', 'auth', 'login', '--claudeai'],
                stdin=slave, stdout=slave, stderr=slave, close_fds=True,
                env={**os.environ, 'BROWSER':'/bin/true'})
        except Exception:
            os.close(master)
            self.auth_pending = False
            raise RuntimeError('Не удалось запустить вход Claude Code') from None
        finally:
            os.close(slave)
        self.auth_process, self.auth_fd = process, master
        self.emit('auth', data={'pending':True})
        def login_reader():
            success = False
            try:
                buffer = ''
                published = False
                deadline = time.monotonic()+600
                while self.auth_pending and not self.closed.is_set() and time.monotonic()<deadline:
                    if select.select([master],[],[],.5)[0]:
                        try:
                            chunk = os.read(master,8192)
                        except OSError:
                            break
                        if not chunk:
                            break
                        buffer = (buffer+chunk.decode(errors='replace'))[-32768:]
                        clean = re.sub(r'\x1b\[[0-?]*[ -/]*[@-~]', '', buffer)
                        match = re.search(r'https://(?:claude\.com|console\.anthropic\.com)/[^\s\x1b]+(?=[\s\x1b])', clean)
                        if match and not published:
                            published = True
                            self.emit('auth', data={'pending':True,'url':match.group(0),'requires_code':True})
                    if process.poll() is not None:
                        break
                # Output is deliberately never logged or emitted: it may contain OAuth secrets.
                if process.poll() is None:
                    if self.auth_pending:
                        try:process.wait(timeout=2)
                        except subprocess.TimeoutExpired:pass
                if self.auth_pending and not self.closed.is_set() and process.poll()==0:
                    self.claude_use_account()
                    status = subprocess.run(['claude','auth','status'],capture_output=True,text=True,timeout=20)
                    account = json.loads(status.stdout) if status.returncode==0 else {}
                    success = account.get('loggedIn') is True and account.get('authMethod')=='claude.ai'
                    if success:
                        # Replace the idle SDK process so it picks up the newly saved credentials.
                        self.process_generation += 1
                        old = self.process
                        old.terminate()
                        try:old.wait(timeout=5)
                        except subprocess.TimeoutExpired:old.kill();old.wait()
                        old.stdin.close()
                        self.claude_start()
                        self.emit('auth',data={'logged_in':True,'account_type':'claudeai'})
                if self.auth_pending and not success:
                    self.emit('auth',data={'error':'Вход Claude Code не завершён. Проверьте код и попробуйте ещё раз.'})
            except Exception:
                if self.auth_pending and not self.closed.is_set():
                    self.emit('auth',data={'error':'Не удалось завершить вход Claude Code. Попробуйте ещё раз.'})
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:process.wait(timeout=5)
                    except subprocess.TimeoutExpired:process.kill();process.wait()
                with self.state_lock:
                    self.auth_fd = None
                    os.close(master)
                    self.auth_process = None
                    self.auth_pending = False
                self.emit('auth',data={'pending':False})
        threading.Thread(target=login_reader,daemon=True).start()

    def claude_use_account(self):
        path = Path.home()/'.claude/settings.json'
        config = json.loads(path.read_text()) if path.exists() else {}
        env = config.get('env',{})
        if not isinstance(env,dict):
            env={}
            config['env']=env
        for key in list(env):
            if key.startswith('ANTHROPIC_') or key.startswith('CLAUDE_CODE_USE_'):
                env.pop(key)
        config.pop('model',None)
        path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        temporary=path.with_suffix('.new')
        temporary.write_text(json.dumps(config))
        temporary.chmod(0o600)
        temporary.replace(path)

    def control(self, message):
        action = message['action']
        if action=='auth_start' and self.active:
            raise RuntimeError('Дождитесь завершения ответа агента')
        if action=='auth_start' and self.agent=='claude':
            self.claude_login()
            return
        if action=='auth_code':
            code=message.get('code','')
            with self.state_lock:
                if self.agent!='claude' or not self.auth_pending or self.auth_fd is None or not 0<len(code)<=2048 or any(not 32<=ord(c)<=126 for c in code):
                    raise RuntimeError('Вход уже завершён или код недопустим')
                os.write(self.auth_fd,(code+'\n').encode())
            return
        if action=='auth_cancel' and self.agent=='claude':
            self.auth_pending=False
            if self.auth_process and self.auth_process.poll() is None:
                self.auth_process.terminate()
            return
        if action == 'cancel':
            if message.get('turn_id') and message['turn_id'] != self.active:
                return
            self.cancelled = True
            if not self.active:
                return
            if self.agent == 'codex' and self.native_turn:
                self.rpc('turn/interrupt', {'threadId': self.thread_id, 'turnId': self.native_turn})
            elif self.agent == 'claude':
                self.native_write({'type': 'control_request', 'request_id': str(uuid.uuid4()), 'request': {'subtype': 'interrupt'}})
            elif self.agent == 'opencode':
                self.http('/session/'+self.thread_id+'/abort', {})
        elif action == 'auth_start' and self.agent == 'codex':
            result = self.rpc('account/login/start', {'type': 'chatgptDeviceCode'})
            self.login_id = result.get('loginId')
            self.emit('auth', data={'logged_in': False, 'device_login': True,
                'url': result.get('verificationUrl'), 'user_code': result.get('userCode')})
        elif action == 'auth_start' and self.agent == 'opencode':
            methods=self.http('/provider/auth').get('openai',[])
            index=next((i for i,value in enumerate(methods) if value.get('type')=='oauth'
                        and any(word in value.get('label','').lower() for word in ('headless','device'))),None)
            if index is None:
                raise RuntimeError('Этот провайдер не предлагает Device Code. Используйте API-ключ в настройках.')
            result=self.http('/provider/openai/oauth/authorize',{'method':index})
            if result.get('method')!='auto':
                raise RuntimeError('Этот способ входа требует другого интерфейса. Используйте API-ключ.')
            instructions=clip(result.get('instructions'),2048)
            code=re.search(r'\b[A-Z0-9]{3,8}-[A-Z0-9]{3,8}\b',instructions)
            self.auth_generation=getattr(self,'auth_generation',0)+1
            generation=self.auth_generation
            self.emit('auth',data={'logged_in':False,'device_login':True,'url':result.get('url'),
                                   'user_code':code.group(0) if code else '', 'instructions':instructions})
            def complete_login():
                try:
                    success=self.http('/provider/openai/oauth/callback',{'method':index},timeout=600)
                    if generation==self.auth_generation:
                        if success:self.opencode_models(prefer_openai=True)
                        self.emit('auth',data={'logged_in':bool(success),'device_login':True,'account_model':self.account_model})
                except Exception:
                    if generation==self.auth_generation:
                        self.emit('auth',data={'logged_in':False,'device_login':True,'error':'Вход не завершён. Попробуйте ещё раз.'})
            threading.Thread(target=complete_login,daemon=True).start()
        elif action=='auth_cancel' and self.agent=='opencode':
            self.auth_generation=getattr(self,'auth_generation',0)+1
        elif action == 'auth_cancel' and self.agent == 'codex' and getattr(self, 'login_id', None):
            self.rpc('account/login/cancel', {'loginId': self.login_id})
            self.emit('auth', data={'logged_in': False, 'device_login': True})
        elif action == 'answer':
            question = self.questions.get(message.get('request_id'))
            if not question:
                raise RuntimeError('Вопрос уже закрыт')
            answers = message.get('answers', {})
            if self.agent == 'codex':
                self.native_write({'id': question['native'], 'result': {'answers': {k: {'answers': v} for k, v in answers.items()}}})
            elif self.agent == 'claude':
                input = {**question['input'], 'answers': {k: ', '.join(v) for k, v in answers.items()}}
                self.native_write({'type': 'control_response', 'response': {'subtype': 'success', 'request_id': question['native'],
                    'response': {'behavior': 'allow', 'updatedInput': input}}})
            else:
                self.http('/question/'+question['native']+'/reply', {'answers': list(answers.values())})
            self.questions.pop(message['request_id'],None)
            self.emit('question_answered',data={'request_id':message['request_id'],'answers':answers})
        else:
            self.emit('error', text='Подключение этого агента настраивается через конфигурацию', data={'code': 'ConfigureProvider'})

    def run(self):
        try:
            getattr(self, self.agent+'_start')()
            commands=queue.Queue(maxsize=64)
            def read_commands():
                while not self.closed.is_set():
                    line=sys.stdin.readline(MAX_LINE+1)
                    commands.put(line)
                    if not line:break
            threading.Thread(target=read_commands,daemon=True).start()
            while not self.closed.is_set():
                if self.process.poll() is not None and not self.auth_pending:
                    self.fail('AgentExited', 'Процесс агента завершился');break
                try:
                    line=commands.get(timeout=1)
                except queue.Empty:
                    continue
                if not line:break
                if len(line) > MAX_LINE:
                    continue
                try:
                    message = json.loads(line)
                    if message.get('op') == 'send':
                        self.send(message)
                    elif message.get('op') == 'control':
                        self.control(message)
                except Exception as error:
                    if message.get('op')=='send':
                        self.fail('AgentRequestFailed', clip(error, 2048))
                    elif message.get('action','').startswith('auth_'):
                        self.emit('auth',data={'error':'Не удалось выполнить вход. Повторите попытку или используйте API-ключ.'})
                    else:
                        self.emit('activity',text=clip(error,2048),data={'error':True})
        except Exception as error:
            self.fail('AgentStartupFailed', clip(error, 2048))
        finally:
            self.closed.set()
            if self.auth_process and self.auth_process.poll() is None:
                self.auth_process.terminate()
            if getattr(self, 'process', None) and self.process.poll() is None:
                self.process.terminate()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--agent', choices=('codex', 'claude', 'opencode'), required=True)
    Bridge(parser.parse_args().agent).run()
