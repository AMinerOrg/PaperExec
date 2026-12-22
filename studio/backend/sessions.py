import asyncio
from contextlib import contextmanager, suppress
import json
import os
import re
from pathlib import Path
import sqlite3
import time
import uuid

from .claude import ClaudeTurn, display, host_failure, read_signature
from . import evidence


class Sessions:
    def __init__(self, database, adapter=ClaudeTurn):
        self.db = sqlite3.connect(database, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute('PRAGMA foreign_keys = ON')
            self.initialize_database()
        except Exception:
            self.db.close()
            raise
        self.config_root = Path(database).resolve().parent / 'claude-connections'
        self.keys = {}
        self.ssh = None
        self.adapter = adapter
        self.active = {}
        self.effective_modes = {}
        self.listeners = {}

    def initialize_database(self):
        application = self.db.execute('PRAGMA application_id').fetchone()[0]
        version = self.db.execute('PRAGMA user_version').fetchone()[0]
        if (application, version) == (0x50455853, 1):
            return
        if application or version or self.db.execute('SELECT 1 FROM sqlite_master LIMIT 1').fetchone():
            raise ValueError('Incompatible Studio database; use --data-dir with a fresh PaperExec directory.')
        self.db.executescript('''
            BEGIN IMMEDIATE;
            CREATE TABLE workspaces (
                id TEXT PRIMARY KEY, path TEXT NOT NULL, path_key TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
                environment TEXT NOT NULL DEFAULT 'local', pinned INTEGER NOT NULL DEFAULT 0,
                hidden INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, last_used_at REAL NOT NULL,
                strategy TEXT NOT NULL DEFAULT 'auto', budget_seconds INTEGER NOT NULL DEFAULT 0,
                download_decisions TEXT NOT NULL DEFAULT '{}', ssh_target TEXT, scale TEXT, deadline REAL,
                max_download_mb INTEGER NOT NULL DEFAULT 500
            );
            CREATE TABLE sessions (
                id TEXT PRIMARY KEY, workspace TEXT NOT NULL, title TEXT NOT NULL,
                model TEXT NOT NULL, native_id TEXT, archived INTEGER DEFAULT 0, updated REAL NOT NULL,
                permission TEXT NOT NULL DEFAULT 'default', effort TEXT NOT NULL DEFAULT '',
                base_url TEXT NOT NULL DEFAULT '', checkpoint TEXT NOT NULL DEFAULT '',
                pinned INTEGER NOT NULL DEFAULT 0, workspace_id TEXT REFERENCES workspaces(id)
            );
            CREATE TABLE events (
                seq INTEGER PRIMARY KEY, session TEXT NOT NULL, payload TEXT NOT NULL
            );
            CREATE INDEX history ON events(session,seq);
            CREATE INDEX by_workspace ON sessions(workspace_id);
            PRAGMA application_id = 0x50455853;
            PRAGMA user_version = 1;
            COMMIT;
        ''')

    @contextmanager
    def transaction(self):
        self.db.execute('BEGIN IMMEDIATE')
        with self.db:
            yield

    def workspace(self, ident):
        row = self.db.execute('SELECT * FROM workspaces WHERE id=? AND hidden=0', (ident,)).fetchone()
        if not row:
            raise ValueError('工作区不存在或已被移除')
        return self.workspace_record(row)

    @staticmethod
    def workspace_record(row):
        result = dict(row)
        result['deadline'] = None
        result.pop('download_decisions', None)
        result['scale'] = json.loads(row['scale']) if row['scale'] else {
            'mode': 'original' if row['strategy'] == 'full' else 'auto', 'value': None, 'minimum': 1}
        return result

    def workspaces(self):
        rows = self.db.execute('''SELECT id,path,name,environment,ssh_target,pinned,last_used_at,strategy,scale,budget_seconds,deadline,max_download_mb FROM workspaces
                                  WHERE hidden=0 ORDER BY pinned DESC,last_used_at DESC''')
        return [self.workspace_record(row) for row in rows]

    def register(self, root):
        now = time.time()
        path = str(root)
        key = os.path.normcase(os.path.normpath(path))
        self.db.execute('''INSERT INTO workspaces(id,path,path_key,name,created_at,last_used_at) VALUES(?,?,?,?,?,?)
                           ON CONFLICT(path_key) DO UPDATE SET hidden=0,last_used_at=excluded.last_used_at''',
                        (uuid.uuid4().hex, path, key, Path(path).name or path, now, now))
        return self.workspace_record(self.db.execute('SELECT * FROM workspaces WHERE path_key=?', (key,)).fetchone())

    def edit_workspace(self, ident, name, pinned, environment=None, ssh_target=None):
        self.workspace(ident)
        if name is not None and not name.strip():
            raise ValueError('工作区名称不能为空')
        if environment is not None and any(turn.row['workspace_id'] == ident for turn in self.active.values()):
            raise ValueError('请等待当前回合结束后再切换执行环境')
        self.db.execute('''UPDATE workspaces SET name=COALESCE(?,name),pinned=COALESCE(?,pinned),
                           environment=COALESCE(?,environment),ssh_target=COALESCE(?,ssh_target) WHERE id=?''',
                        (name.strip() if name else None, pinned, environment, ssh_target, ident))

    def remove_workspace(self, ident):
        with self.transaction():
            self.workspace(ident)
            sessions = [row[0] for row in self.db.execute('SELECT id FROM sessions WHERE workspace_id=?', (ident,))]
            if any(key in self.active for key in sessions):
                raise ValueError('该工作区有正在执行的会话，请先中断或等待结束')
            self.db.execute('UPDATE sessions SET archived=1 WHERE workspace_id=?', (ident,))
            self.db.execute('UPDATE workspaces SET hidden=1 WHERE id=?', (ident,))
        for key in sessions:
            self.keys.pop(key, None)
            self.publish(key, {'type':'workspace'})

    def delete(self, ident):
        self.get(ident)
        if ident in self.active:
            raise ValueError('请先停止当前回合再删除会话')
        with self.transaction():
            self.db.execute('DELETE FROM events WHERE session=?', (ident,))
            self.db.execute('DELETE FROM sessions WHERE id=?', (ident,))
        self.keys.pop(ident, None)
        self.effective_modes.pop(ident, None)
        self.publish(ident, {'type':'workspace'})

    def download_decisions(self, ident):
        value = self.db.execute('SELECT download_decisions FROM workspaces WHERE id=?', (ident,)).fetchone()
        return json.loads(value[0]) if value else {}

    def decide_download(self, session, digest, allow):
        row = self.editable(session)
        ident = row['workspace_id']
        if not ident or self.workspace(ident)['max_download_mb'] != 500:
            raise ValueError('请先选择工作区并清除旧版下载限制')
        if any(turn.row['workspace_id'] == ident for turn in self.active.values()):
            raise ValueError('请等待当前工作区回合结束')
        root = Path(row['workspace'])
        items = evidence.material_inventory(root, lambda path: None, evidence.task(root).get('task_id'))
        pending = {item['review']['digest']: item['review'] for item in items if item.get('review')}
        decisions = {key: value for key, value in self.download_decisions(ident).items() if key in pending}
        if digest not in pending or digest in decisions:
            raise ValueError('下载请求已变更或已处理，请刷新后重试')
        if allow and pending[digest]['bytes'] > pending[digest]['free']:
            raise ValueError('下载目标磁盘空间不足，请清理空间或提供已有材料')
        decisions[digest] = allow
        if len(decisions) > 100:
            raise ValueError('请先完成已确认的下载，再处理其他材料')
        self.db.execute('UPDATE workspaces SET download_decisions=? WHERE id=?', (json.dumps(decisions), ident))

    def planning(self, ident, settings):
        self.workspace(ident)
        if any(turn.row['workspace_id'] == ident for turn in self.active.values()):
            raise ValueError('当前工作区仍有回合在执行')
        scale = settings.scale.model_dump()
        if settings.strategy == 'full' and 'scale' not in settings.model_fields_set:
            scale['mode'] = 'original'
        self.db.execute('''UPDATE workspaces SET strategy=?,scale=?,budget_seconds=?,max_download_mb=?,deadline=NULL
                           WHERE id=?''', (settings.strategy, json.dumps(scale), settings.budget_seconds, settings.max_download_mb, ident))

    def get(self, ident):
        row = self.db.execute('SELECT * FROM sessions WHERE id=?', (ident,)).fetchone()
        if not row:
            raise ValueError('会话不存在')
        return dict(row)

    def listing(self):
        rows = self.db.execute('''SELECT id,workspace,workspace_id,title,model,permission,effort,base_url,archived,pinned
                                  FROM sessions ORDER BY pinned DESC,updated DESC''')
        return [dict(row, busy=row['id'] in self.active, effective_permission=self.effective_modes.get(row['id']),
                     needs_key=bool(row['base_url'] and row['id'] not in self.keys))
                for row in rows]

    def editable(self, ident):
        row = self.get(ident)
        if ident in self.active or row['archived']:
            raise ValueError('请在会话空闲且未归档时修改设置')
        return row

    def configure(self, ident, model, permission, effort):
        row = self.editable(ident)
        if not row['workspace'] and permission != 'default':
            raise ValueError('讨论模式不开放工具权限')
        self.db.execute('UPDATE sessions SET model=?,permission=?,effort=? WHERE id=?',
                        (model, permission, effort, ident))
        self.effective_modes.pop(ident, None)

    def attach(self, ident, workspace):
        if self.editable(ident)['workspace']:
            raise ValueError('会话已有工作区，请新建会话切换目录')
        with self.transaction():
            target = self.register(workspace)
            self.db.execute('UPDATE sessions SET workspace=?,workspace_id=?,native_id=NULL,checkpoint=?,updated=? WHERE id=?',
                            (target['path'], target['id'], '', time.time(), ident))
        self.publish(ident, {'type': 'notice', 'text': '已绑定工作区。Claude 将从新上下文开始，之前的讨论仅供查看。'}, True)
        self.publish(ident, {'type': 'workspace'})

    def connect_provider(self, ident, url, key):
        row = self.editable(ident)
        self.effective_modes.pop(ident, None)
        if url != row['base_url']:
            self.db.execute('UPDATE sessions SET base_url=?,native_id=NULL,checkpoint=? WHERE id=?', (url, '', ident))
            if row['native_id']:
                self.publish(ident, {'type': 'notice', 'text': '连接已切换。下轮从新的 Claude 上下文开始，原消息仅供查看。'}, True)
        if key:
            self.keys[ident] = key
        else:
            self.keys.pop(ident, None)

    def create(self, workspace, title, model, effort='', permission='default', text='', language=''):
        ident = uuid.uuid4().hex
        if not workspace and permission != 'default':
            raise ValueError('讨论模式不开放工具权限')
        with self.transaction():
            target = self.register(workspace) if workspace else None
            self.db.execute('''INSERT INTO sessions(id,workspace,workspace_id,title,model,effort,permission,updated)
                               VALUES(?,?,?,?,?,?,?,?)''',
                            (ident, target['path'] if target else '', target['id'] if target else None,
                             title or '新会话', model, effort, permission, time.time()))
            if text:
                self.start(ident, text, language)
        return ident

    def update(self, ident, title, archived, pinned=None):
        row = self.get(ident)
        if archived and ident in self.active:
            raise ValueError('请先停止当前回合再归档')
        with self.transaction():
            if row['archived'] and not archived and row['workspace_id']:
                self.db.execute('UPDATE workspaces SET hidden=0,last_used_at=? WHERE id=?', (time.time(), row['workspace_id']))
            self.db.execute('UPDATE sessions SET title=?,archived=?,pinned=COALESCE(?,pinned),updated=? WHERE id=?',
                            (title, archived, pinned, time.time(), ident))
        if archived:
            self.keys.pop(ident, None)
        self.publish(ident, {'type':'workspace'})

    def recovery(self, row):
        if row['checkpoint']:
            checkpoint = json.loads(row['checkpoint'])
            if checkpoint.get('state') == 'running':
                checkpoint.update(state='paused', category='restart')
            return checkpoint
        if row['native_id']:
            last = self.db.execute('SELECT payload FROM events WHERE session=? ORDER BY seq DESC LIMIT 1', (row['id'],)).fetchone()
            event = json.loads(last[0]) if last else {}
            if event.get('type') == 'error' and 'exceeded maximum buffer size' in event.get('text', ''):
                return dict(state='paused', category='message_size', pending=['Read'])

    def snapshot(self, ident):
        rows = self.db.execute('SELECT payload FROM events WHERE session=? ORDER BY seq', (ident,))
        active = self.active.get(ident)
        session = self.db.execute('SELECT id,native_id,checkpoint FROM sessions WHERE id=?', (ident,)).fetchone()
        return {'type': 'history', 'items': [json.loads(row[0]) for row in rows], 'busy': bool(active),
                'recovery': self.recovery(session) if session and not active else None,
                'activity': active.activity if active else '',
                'turnId': active.turn_id if active else None,
                'partial': active.partial if active else '', 'requests': list(active.requests.values()) if active else []}

    def publish(self, ident, event, persist=False):
        if persist:
            self.db.execute('INSERT INTO events(session,payload) VALUES(?,?)', (ident, json.dumps(event, ensure_ascii=False)))
        for queue in self.listeners.get(ident, ()):
            queue.put_nowait(event)

    def connection(self, ident):
        row = self.get(ident)
        if row['archived']:
            raise ValueError('请先恢复归档会话')
        if row['base_url']:
            if ident not in self.keys:
                raise ValueError('请在右上角的宿主设置中重新填写 API Key，或恢复本机配置。')
            row['api_key'] = self.keys[ident]
            row['config_dir'] = str(self.config_root / ident)
        return row

    def start(self, ident, text, language='', *, owner_action=None):
        row = self.connection(ident)
        if language not in ('', 'zh', 'en'):
            raise ValueError('Unsupported language')
        row['language'] = language
        if ident in self.active:
            raise ValueError('此会话正在执行，请等待或先中断')
        if not row['workspace']:
            row['discussion_dir'] = str(self.config_root.parent / 'discussions' / ident)
        elif any(turn.row['workspace_id'] == row['workspace_id'] for turn in self.active.values()):
            raise ValueError('此工作区已有会话正在执行，请等待或先中断')
        if not text.strip() or len(text) > 60000:
            raise ValueError('消息长度应为 1 至 60000 字符')
        if row['workspace_id']:
            workspace = self.workspace(row['workspace_id'])
            row['download_decisions'] = self.download_decisions(row['workspace_id'])
            for key in ('environment', 'ssh_target', 'strategy', 'scale', 'budget_seconds', 'deadline', 'max_download_mb'):
                row[key] = workspace[key]
            if row['environment']=='ssh' and self.ssh:
                target = row['ssh_target']
                if evidence.ssh_profiles.load(target)['profile'].get('auth')=='password':
                    row['ssh_bridge'] = self.ssh.endpoint(row['workspace_id'],target)
                    if not row['ssh_bridge']:
                        raise ValueError('SSH 已断开，请在执行环境中重新认证后继续')
        row['recovery'] = self.recovery(row)
        row['review_runs'] = bool((row['recovery'] or {}).get('review_runs'))
        turn = Turn(self, row)
        turn.save_progress('running')
        self.active[ident] = turn
        title = text.strip().splitlines()[0][:28] if row['title'] == '新会话' else row['title']
        self.db.execute('UPDATE sessions SET updated=?,title=? WHERE id=?', (time.time(), title, ident))
        if row['workspace_id']:
            self.db.execute('UPDATE workspaces SET last_used_at=? WHERE id=?', (time.time(), row['workspace_id']))
        turn.emit('user', text)
        self.effective_modes.pop(ident, None)
        self.publish(ident, {'type': 'busy', 'value': True, 'turnId': turn.turn_id})
        turn.task = asyncio.create_task(turn.run(text,owner_action))

    async def close(self):
        for turn in self.active.values():
            turn.shutting_down = not turn.stopping and not turn.finishing.is_set()
        await asyncio.gather(*(turn.stop() for turn in list(self.active.values())), return_exceptions=True)
        self.keys.clear()
        self.db.close()


class Turn:
    def __init__(self, store, row):
        self.store = store
        self.row = row
        self.ident = row['id']
        self.turn_id = uuid.uuid4().hex
        if row['workspace_id']:
            row['studio_origin'] = ':'.join((row['workspace_id'], self.ident, self.turn_id))
        self.selected = []
        self.finishing = asyncio.Event()
        self.partial = ''
        self.tick = time.monotonic()
        self.tools = {}
        self.steps = {}
        self.reads = {}
        self.writes = {}
        self.shutting_down = False
        self.last_success = (row.get('recovery') or {}).get('last_success')
        self.activity = ''
        self.response_phase = 'first_response'
        self.elapsed = {}
        self.retries = 0
        self.requests = {}
        self.pending = {}
        self.stopping = False
        self.adapter = store.adapter(row, self.emit, self.bind, self.ask)

    def save_progress(self, state, category=None):
        checkpoint = dict(state=state, turn=self.turn_id, time=int(time.time()), category=category,
                          retries=self.retries, phases={key:round(value,1) for key,value in self.elapsed.items()},
                          last_success=self.last_success, pending=list(self.steps.values())[:20],
                          reads=list(self.reads.values())[:20], writes=list(self.writes.values())[:20],
                          review_runs=any(phase in ('setup','experiment') for phase in self.tools.values())
                                      or bool(self.row.get('review_runs')))
        self.store.db.execute('UPDATE sessions SET checkpoint=? WHERE id=?',
                              (json.dumps(checkpoint) if state != 'done' else '', self.ident))
        return checkpoint

    def bind(self, native_id):
        if native_id and native_id != self.row['native_id']:
            self.row['native_id'] = native_id
            self.store.db.execute('UPDATE sessions SET native_id=? WHERE id=?', (native_id, self.ident))

    def active_phase(self):
        return 'approval' if self.requests else self.activity or next(iter(self.tools.values()),self.response_phase)

    def live_timing(self):
        phase = self.active_phase()
        elapsed = self.elapsed.copy()
        elapsed[phase] = elapsed.get(phase,0) + time.monotonic()-self.tick
        return dict(phase=phase, retries=self.retries, phases={key:round(value,1) for key,value in elapsed.items()})

    def account(self):
        now = time.monotonic()
        phase = self.active_phase()
        self.elapsed[phase] = self.elapsed.get(phase,0) + now-self.tick
        self.tick = now

    def emit(self, kind, text, **fields):
        if kind=='activity' and text=='retry':
            self.retries += 1
        if kind == 'mode':
            self.store.effective_modes[self.ident] = text
            self.store.publish(self.ident, {'type': 'workspace'})
            return
        if kind in ('tool','output','assistant','activity') or (kind=='delta' and (self.activity or self.response_phase!='streaming')):
            self.account()
            if kind!='activity':
                self.response_phase = 'streaming' if kind=='delta' else 'next_response'
            status = text if kind=='activity' else ''
            if self.activity != status:
                self.activity = status
                self.store.publish(self.ident,dict(type='activity',text=status))
            if kind=='activity':
                return
        if kind in ('tool', 'output'):
            fields['timestamp'] = round(time.time() * 1000)
            ident = fields.get('toolId')
            if kind == 'tool' and ident:
                phase = 'tools'
                name = fields.get('name')
                step = name if name in ('Read','Write','Edit','Grep','Glob','Bash','PowerShell','Skill') else 'tool'
                if fields.get('name') in ('Bash','PowerShell') and 'paperexec.py' in text:
                    match = re.search(r'paperexec\.py[^\w]+(\w+)',text)
                    action = match[1] if match else ''
                    if action in ('acquire','materials','register','init','jobs','environment','plan','claim','run','verify','attach','wait'):
                        step = action
                    if action=='environment' or (action=='run' and '--setup' in text):
                        phase = 'setup'
                    elif action in ('plan','map','contract','claim','batch','init'):
                        phase = 'planning'
                    elif action in ('materials','acquire'):
                        phase = 'materials'
                    elif action in ('run','attach','wait','repair'):
                        phase = 'experiment'
                    elif action in ('verify','check','deliver'):
                        phase = 'verification'
                self.tools[ident] = phase
                self.steps[ident] = step
                if step == 'Read' and self.row.get('workspace'):
                    with suppress(ValueError, OSError, TypeError, AttributeError, KeyError):
                        self.reads[ident] = read_signature(Path(self.row['workspace']), json.loads(text))
                if step in ('Write','Edit') and self.row.get('workspace') and fields.get('fileKey'):
                    self.writes[ident] = fields.pop('fileKey')
            elif kind == 'output' and ident in self.tools:
                del self.tools[ident]
                self.reads.pop(ident, None)
                self.writes.pop(ident, None)
                step = self.steps.pop(ident)
                if not fields.get('failed'):
                    self.last_success = step
                    if step == 'jobs':
                        self.row['jobs_reviewed'] = True
            self.save_progress('running')
        if kind == 'assistant' and not self.tools:
            tool_phases = {'tools','planning','setup','materials','experiment','verification'}
            tools = sum(value for key,value in self.elapsed.items() if key in tool_phases)
            phases = {key:round(value,1) for key,value in self.elapsed.items() if value>=.05 or key=='first_response'}
            if phases:
                fields['timing'] = dict(tools=round(tools),other=round(sum(self.elapsed.values())-tools),phases=phases,retries=self.retries)
        if self.row.get('api_key'):
            text = text.replace(self.row['api_key'], '[hidden]')
        if kind == 'delta':
            self.partial += text
        elif kind == 'assistant':
            self.partial = ''
        self.store.publish(self.ident, {'type': kind, 'text': text, **fields}, kind != 'delta')

    async def ask(self, name, data):
        if self.stopping:
            return None
        key = uuid.uuid4().hex
        request = {'type': 'permission', 'id': key, 'name': name, 'text': display(data),
                   'upload': name in ('OpenSandbox · 上传文件','SSH · 上传文件'),
                   'questions': data.get('questions', []) if name == 'AskUserQuestion' else []}
        if request['upload']:
            request['text'] = json.dumps(data,ensure_ascii=False,indent=2)
        started = time.monotonic()
        answer = None
        self.account()
        self.requests[key] = request
        self.pending[key] = asyncio.get_running_loop().create_future()
        self.store.publish(self.ident, request)
        try:
            answer = await self.pending[key]
            return answer
        finally:
            self.account()
            del self.requests[key], self.pending[key]
            self.store.publish(self.ident, {'type': 'resolved', 'id': key})
            if request['upload']:
                decision = 'cancelled' if not answer else 'denied' if not answer.get('allow') else 'task' if answer.get('task') else 'once'
                self.store.publish(self.ident, dict(type='upload_review', text=decision, timestamp=round(time.time()*1000),
                    target='ssh' if name.startswith('SSH') else 'opensandbox', seconds=round(time.monotonic()-started,2),
                    changed=data.get('内容变化文件数',0),
                    batch=len(data.get('本批待授权文件',[])), additional=len(data.get('仅任务授权包含的后续文件',[]))), True)

    def reply(self, message):
        future = self.pending.get(message.get('id'))
        if not future or future.done():
            raise ValueError('该审批已过期或已处理')
        future.set_result({'allow': message.get('allow') is True, 'task': message.get('task') is True,
                           'answers': message.get('answers') or {}})

    async def stop(self, selected=None, turn_id=None):
        if turn_id is not None and turn_id != self.turn_id:
            raise ValueError('当前回合已改变，请刷新后重试')
        if selected is not None:
            if (not self.row['workspace'] or turn_id != self.turn_id or not isinstance(selected, list)
                    or not 1 <= len(selected) <= 100 or not all(isinstance(ident, str) and evidence.RUN_ID.fullmatch(ident) for ident in selected)):
                raise ValueError('请明确选择本轮启动的后台实验')
        if self.stopping or self.finishing.is_set():
            await asyncio.shield(self.task)
            return
        self.selected = list(dict.fromkeys(selected or []))
        self.stopping = True
        for future in self.pending.values():
            if not future.done():
                future.set_result(None)
        try:
            await asyncio.wait_for(self.adapter.interrupt(), timeout=3)
            await asyncio.wait_for(self.finishing.wait(), timeout=3)
        except Exception:
            if not self.finishing.is_set():
                self.task.cancel()
        with suppress(asyncio.CancelledError):
            await asyncio.shield(self.task)

    async def run(self, text, owner_action=None):
        error = None
        host_started = False
        try:
            recovery = self.row.get('recovery')
            if recovery and self.row.get('workspace'):
                self.emit('activity', 'recovering')
                try:
                    runs = await asyncio.to_thread(evidence.unsettled_runs, Path(self.row['workspace']))
                    self.row['review_runs'] = bool(runs or recovery.get('review_runs'))
                    self.row['unsettled'] = runs[:20]
                except (OSError, ValueError):
                    self.row['review_runs'] = True
                self.emit('notice', '正在从中断点接续。请先检查未结算实验，不要重复提交。' if self.row['review_runs'] else '正在从中断点接续，不自动重放上次操作。')
                if self.stopping:
                    return
            if self.row.get('environment') == 'ssh' and self.row.get('ssh_target'):
                self.emit('activity','preflight')
                try:
                    facts = await asyncio.to_thread(evidence.ssh_profiles.observations, self.row['ssh_target'],
                                                    refresh=bool(owner_action), endpoint=self.row.get('ssh_bridge',''))
                    self.row['ssh_readiness'] = json.dumps({key:facts.get(key) for key in ('python','pip','bootstrap','packages')})
                    if facts.get('bootstrap') == 'unavailable' and owner_action and not facts.get('existing_python'):
                        raise ValueError('SSH 无法创建独立 Python 环境，请检查 venv、ensurepip、磁盘和目录权限，或更换解释器后重新检测。')
                except (ValueError, OSError) as exc:
                    if owner_action:
                        raise
                    self.emit('notice', str(exc))
                    self.row['ssh_readiness'] = 'not ready; diagnose before any setup or upload'
                finally:
                    self.emit('activity','')
                if self.stopping:
                    return
            if owner_action:
                await asyncio.to_thread(evidence.command, Path(self.row['workspace']),owner_action,workspace=self.row)
                if self.stopping:
                    return
            host_started = True
            await self.adapter.run(text)
        except asyncio.CancelledError:
            self.stopping = True
        except Exception as exc:
            category, error = host_failure(exc)
        finally:
            self.finishing.set()
            if self.shutting_down:
                category, error = 'restart', 'Studio 服务关闭，当前回合已暂停。'
            paused = host_started and (self.shutting_down or (not self.stopping and bool(error)))
            checkpoint = None
            try:
                if self.partial:
                    self.emit('assistant', self.partial)
                if not host_started and self.row.get('recovery'):
                    checkpoint = self.row['recovery']
                    self.store.db.execute('UPDATE sessions SET checkpoint=? WHERE id=?', (json.dumps(checkpoint), self.ident))
                elif paused:
                    checkpoint = self.save_progress('paused', category)
                else:
                    self.save_progress('done')
                if self.row.get('workspace') and host_started and (paused or (not self.stopping and self.row.get('recovery'))):
                    try:
                        await asyncio.to_thread(evidence.host_checkpoint, self.row, checkpoint if paused else None)
                    except (OSError, ValueError, RuntimeError):
                        self.emit('notice', '工作区检查点不可写，恢复信息仅保存在 Studio。')
                if self.stopping and not self.shutting_down:
                    self.emit('notice', await asyncio.to_thread(evidence.interruption_notice, self.row, self.selected))
                elif error:
                    self.emit('error', error[:2000], category=category)
            finally:
                self.store.active.pop(self.ident, None)
                self.store.publish(self.ident, {'type': 'busy', 'value': False, 'recovery': checkpoint})
