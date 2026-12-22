import asyncio
from contextlib import asynccontextmanager, suppress
import csv
from functools import partial
import io
import json
from itertools import islice
import os
import re
import secrets
import shutil
from pathlib import Path
import subprocess
import sys
import time
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

from . import evidence, ssh
from .claude import ClaudeTurn, local_plugin, model_catalog
from .sessions import Sessions
from .sandbox import Problem, SandboxService


DIST = Path(__file__).resolve().parents[1] / 'frontend/dist'
ModelName = Annotated[str, Field(max_length=160, pattern=r'^(?:[a-zA-Z0-9._:/-]+(?:\[1m\])?)?$')]
Effort = Literal['', 'low', 'medium', 'high', 'xhigh', 'max']


class Folder(BaseModel):
    path: str = Field(default='', max_length=4096)


class Settings(BaseModel):
    model_config = ConfigDict(extra='forbid')
    model: ModelName = ''
    permission: Literal['default', 'plan', 'acceptEdits', 'auto', 'dontAsk'] = 'default'
    effort: Effort = ''


class Connection(BaseModel):
    model_config = ConfigDict(extra='forbid')
    base_url: str = Field(default='', max_length=1024)
    api_key: SecretStr = SecretStr('')


class Create(Settings):
    language: Literal['en','zh',''] = ''
    workspace: str = Field(default='', max_length=4096)
    workspace_id: str = ''
    title: str = Field(default='', max_length=100)
    text: str = Field(default='', max_length=60000)


class Edit(BaseModel):
    title: str = Field(min_length=1, max_length=100)
    archived: bool
    pinned: bool | None = None


class SSHTest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    selection: str = Field(default='',max_length=150)
    default_root: str | None = Field(default=None,max_length=2048)
    edit: bool = False
    auth: Literal['key','password'] = 'key'
    password: SecretStr = Field(default=SecretStr(''),max_length=4096)
    alias: str = Field(default='',max_length=128)
    host: str = Field(default='',max_length=253)
    user: str = Field(default='',max_length=128)
    port: int = Field(default=22,ge=1,le=65535)
    python: str = Field(default='python3',max_length=512)
    work_root: str = Field(default='~/paperexec/tasks',max_length=2048)
    browse_only: bool = False
    reuse_ticket: str = Field(default='',max_length=64)


class SSHDirectory(BaseModel):
    model_config = ConfigDict(extra='forbid')
    ticket: str = Field(default='',max_length=64)
    workspace: str = Field(default='',max_length=64)
    target: str = Field(default='',max_length=64)
    path: str = Field(max_length=2048)
    create: str = Field(default='',max_length=255)
    nearest: bool = False


class WorkspaceEdit(BaseModel):
    model_config = ConfigDict(extra='forbid')
    environment: Literal['local', 'opensandbox','ssh'] | None = None
    ssh_target: str | None = Field(default=None,pattern='^[a-f0-9]{64}$')
    ssh_ticket: str | None = Field(default=None,max_length=64)
    ssh_default: bool = False
    name: str | None = Field(default=None, min_length=1, max_length=100)
    pinned: bool | None = None


class Scale(BaseModel):
    model_config = ConfigDict(extra='forbid')
    mode: Literal['auto', 'original', 'exact', 'cap', 'percent'] = 'auto'
    value: int | None = Field(default=None, ge=1, le=10**12, strict=True)
    minimum: int = Field(default=1, ge=1, le=10**12, strict=True)

    @model_validator(mode='after')
    def validate_scale(self):
        if (self.mode in ('auto', 'original')) != (self.value is None):
            raise ValueError('规模设置与数值不匹配')
        if self.mode == 'percent' and self.value > 100:
            raise ValueError('比例不能超过 100%')
        if self.mode in ('cap', 'exact') and self.minimum > self.value:
            raise ValueError('最低样本量超过目标')
        return self


class UploadGrant(BaseModel):
    model_config = ConfigDict(extra='forbid')
    task_id: str = Field(min_length=1,max_length=128)
    workspace_id: str = Field(min_length=1,max_length=128)
    target: str = Field(pattern='^[a-f0-9]{64}$')


class DownloadContinuation(BaseModel):
    model_config = ConfigDict(extra='forbid')
    workspace_id: str = Field(min_length=1, max_length=128)
    digest: str = Field(pattern='^[a-f0-9]{64}$')
    language: Literal['en','zh',''] = ''


class PlanContinuation(DownloadContinuation):
    plan_id: str = Field(pattern='^(all|plan-[0-9a-f]{12})$')
    fixed: bool = Field(default=False, strict=True)


class Planning(BaseModel):
    model_config = ConfigDict(extra='forbid')
    scale: Scale = Field(default_factory=Scale)
    strategy: Literal['auto', 'full', 'reduced']
    budget_seconds: int = Field(ge=0, le=604800)
    max_download_mb: int = Field(ge=1, le=102400)


class Claim(BaseModel):
    id: str = Field(pattern=r'^[A-Za-z0-9_-]{1,80}$')
    description: str = Field(min_length=1, max_length=2000)
    kind: str = Field(pattern='^(scalar|range|table|figure|qualitative|execution)$')


class StageArchive(BaseModel):
    digest: str = Field(pattern='^[0-9a-f]{64}$')


def directory(name):
    path = Path(name.strip()).expanduser()
    if not path.is_absolute() or not path.is_dir():
        raise ValueError('请输入本机已有目录的绝对路径')
    return path.resolve()


def checked_workspace(path):
    root = directory(path)
    evidence.task(root)
    return root


def headless_linux():
    return sys.platform == 'linux' and not (os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY'))


def can_open_directory():
    if sys.platform == 'darwin':
        return os.access('/usr/bin/open', os.X_OK)
    return sys.platform != 'linux' or (not headless_linux() and shutil.which('xdg-open') is not None)


def open_directory(path):
    root = directory(path)
    if sys.platform == 'darwin':
        try:
            subprocess.run(['/usr/bin/open', str(root)], check=True, capture_output=True, timeout=10)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError('无法在 Finder 中打开目录，请检查访问权限或使用「复制路径」。') from exc
    elif os.name == 'nt':
        os.startfile(str(root), 'explore')
    else:
        if not can_open_directory():
            raise ValueError('打开文件夹需要图形桌面和 xdg-open，请使用「复制路径」。')
        subprocess.Popen(['xdg-open', str(root)])


def pick_folder(initial):
    if headless_linux():
        return {'path': None, 'fallback': 'web'}
    result = subprocess.run([sys.executable, '-I', '-X', 'utf8', str(Path(__file__).with_name('picker.py')), initial],
                            capture_output=True, encoding='utf-8', errors='replace', timeout=300,
                            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
    if result.returncode:
        return {'path': None, 'fallback': 'web'}
    selected = result.stdout.rstrip('\r\n')
    return {'path': str(directory(selected)) if selected else None}


def connection_url(value):
    url = value.strip().rstrip('/')
    if not url:
        return ''
    parsed = urlsplit(url)
    local = parsed.hostname in {'localhost', '127.0.0.1', '::1'}
    if (not parsed.hostname or parsed.username is not None or parsed.query or parsed.fragment
            or parsed.port == 0 or '\\' in url or any(char.isspace() for char in url)
            or (parsed.scheme != 'https' and not (parsed.scheme == 'http' and local))):
        raise ValueError('请使用 HTTPS 服务地址或本机 HTTP 地址，不要在地址中包含凭据、查询参数或片段。')
    return url


def create_app(database, port, adapter=ClaudeTurn):
    index = DIST / 'index.html'
    frontend_build = index.read_bytes() if index.is_file() else None

    def check_build(data):
        if frontend_build and index.is_file() and index.read_bytes() != frontend_build:
            data['restartRequired'] = True
        return data

    @asynccontextmanager
    async def lifespan(app):
        with local_plugin() as plugin:
            factory = partial(ClaudeTurn, plugin=plugin) if adapter is ClaudeTurn else adapter
            app.state.sessions = Sessions(database, factory)
            app.state.sessions.ssh = connections
            try:
                yield
            finally:
                await app.state.sessions.close()
                await connections.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    hosts = {f'127.0.0.1:{port}', f'localhost:{port}'}
    picker_lock = asyncio.Lock()
    catalog_lock = asyncio.Lock()
    catalogs = {}
    ssh_tests = {}
    connections = ssh.Connections()
    sandbox_service = SandboxService(lambda: any(turn.row.get('environment') == 'opensandbox'
                                                for turn in app.state.sessions.active.values()))

    def trusted(headers, require_origin):
        host = headers.get('host')
        origin = headers.get('origin')
        return host in hosts and (origin == f'http://{host}' or (not require_origin and not origin))

    @app.middleware('http')
    async def local_only(request: Request, call_next):
        if not trusted(request.headers, request.method != 'GET'):
            return JSONResponse({'detail': '仅限本机工作台访问'}, 403)
        response = await call_next(request)
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['Cross-Origin-Resource-Policy'] = 'same-origin'
        response.headers['Content-Security-Policy'] = (
            "default-src 'none'; object-src 'self'; frame-ancestors 'self'; base-uri 'none'"
            if response.headers.get('content-type') == 'application/pdf' else
            f"default-src 'self'; connect-src 'self' ws://{request.headers['host']}; "
            "style-src 'self' 'unsafe-inline'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'"
        )
        if request.url.path.startswith('/api/'):
            response.headers['Cache-Control'] = 'no-store'
        elif request.url.path in ('/', '/index.html'):
            response.headers['Cache-Control'] = 'no-cache, must-revalidate'
        return response

    @app.exception_handler(Problem)
    async def sandbox_error(request, exc):
        return JSONResponse(exc.data, 400)

    @app.exception_handler(ValueError)
    @app.exception_handler(OSError)
    @app.exception_handler(subprocess.TimeoutExpired)
    async def invalid(request, exc):
        return JSONResponse({'detail': str(exc)}, 400)

    def session(ident):
        row = app.state.sessions.get(ident)
        if row['archived']:
            raise ValueError('请先恢复归档会话')
        if not row['workspace']:
            raise ValueError('请先选择工作区')
        return Path(row['workspace']), row['native_id']

    @app.get('/api/models')
    async def models(ident: str = '', model: ModelName = ''):
        row = app.state.sessions.connection(ident) if ident else {}
        row['model'] = model
        async with catalog_lock:
            if not row.get('base_url') and model in catalogs:
                expires, result = catalogs[model]
                if time.monotonic() < expires:
                    return result
            try:
                result = await asyncio.wait_for(model_catalog(row), timeout=12)
            except Exception as exc:
                raise ValueError('暂时无法读取 Claude Code 模型列表，请重试。') from exc
            if not row.get('base_url'):
                if len(catalogs) >= 32:
                    catalogs.clear()
                catalogs[model] = (time.monotonic() + 60, result)
            return result

    @app.post('/api/directories/pick')
    async def pick(data: Folder):
        if picker_lock.locked():
            raise ValueError('已有目录选择窗口，请先完成选择。')
        async with picker_lock:
            try:
                return await asyncio.to_thread(pick_folder, data.path)
            except subprocess.TimeoutExpired as exc:
                raise ValueError('目录选择超时，请重新选择。') from exc

    @app.get('/api/directories')
    def directories(path: str = ''):
        root = directory(path) if path else Path.home()
        children = sorted((item.name for item in root.iterdir() if not item.name.startswith('.') and item.is_dir()), key=str.casefold)
        drives = [f'{letter}:\\' for letter in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ' if os.name == 'nt' and Path(f'{letter}:\\').is_dir()]
        return {'path': str(root), 'parent': str(root.parent), 'children': [str(root / name) for name in children], 'drives': drives}

    @app.get('/api/sessions')
    async def listing():
        return app.state.sessions.listing()

    @app.get('/api/workspaces')
    async def workspaces():
        rows = app.state.sessions.workspaces()
        def availability():
            can_open = can_open_directory()
            for row in rows:
                row['can_open'] = can_open
                path = Path(row['path'])
                try:
                    row['available'] = path.is_absolute() and path.is_dir()
                except OSError:
                    row['available'] = False
            return rows
        return await asyncio.to_thread(availability)

    @app.post('/api/workspaces')
    async def register(data: Folder):
        root = await asyncio.to_thread(checked_workspace, data.path)
        return dict(app.state.sessions.register(root), available=True, can_open=can_open_directory())

    @app.get('/api/ssh/servers')
    @app.get('/api/workspaces/{ident}/ssh/servers')
    async def ssh_servers(ident: str = ''):
        current = app.state.sessions.workspace(ident)['ssh_target'] if ident else None
        return await asyncio.to_thread(evidence.ssh_profiles.server_choices,current)

    @app.get('/api/workspaces/{ident}/ssh/status')
    async def ssh_status(ident: str):
        workspace = app.state.sessions.workspace(ident)
        target = workspace['ssh_target']
        connected = workspace['environment']=='ssh' and bool(connections.endpoint(ident,target))
        record = connections.links[ident,target]['record'] if connected else {}
        return dict(target=target,connected=connected,resources=record.get('resources'),checked_at=record.get('checked_at'))

    @app.post('/api/ssh/test')
    async def ssh_test(request: Request):
        try:
            data = SSHTest.model_validate(await request.json())
        except ValueError:
            raise ValueError('请检查 SSH 服务器和认证设置') from None
        profiles = evidence.ssh_profiles
        value = profiles.resolve(**data.model_dump(exclude={'password','browse_only','reuse_ticket','default_root'}))
        ticket = secrets.token_hex(24)
        if data.reuse_ticket:
            prior = ssh_tests.get(data.reuse_ticket)
            if (not prior or time.time()-prior['checked_at']>=600 or data.auth!='password' or data.browse_only
                    or profiles.server_key(prior['profile'])!=profiles.server_key(value)):
                raise ValueError('SSH 验证已失效，请重新认证')
            del ssh_tests[data.reuse_ticket]
        if data.auth=='password':
            record = await connections.test(ticket,value,data.password.get_secret_value(),reuse=data.reuse_ticket,browse_only=data.browse_only)
        elif data.browse_only:
            record = dict(profile=value,resources={},checked_at=time.time())
        else:
            record = await asyncio.to_thread(profiles.probe,value)
        if data.browse_only:
            record['browse_only'] = True
        for key in list(ssh_tests):
            if time.time()-ssh_tests[key]['checked_at']>=600 or len(ssh_tests)>=32:
                connections.discard(key)
                del ssh_tests[key]
        ssh_tests[ticket] = record
        return dict(target=profiles.identifier(value),ticket=ticket,resources=record['resources'],valid_until=record['checked_at']+600)

    @app.post('/api/ssh/folders')
    async def ssh_folders(data: SSHDirectory):
        profiles = evidence.ssh_profiles
        if data.ticket:
            record = ssh_tests.get(data.ticket)
            if not record or time.time()-record['checked_at']>=600:
                raise ValueError('SSH 验证已失效，请重新认证')
            connection = connections.pending.get(data.ticket)
        else:
            workspace = app.state.sessions.workspace(data.workspace)
            if (workspace['environment']!='ssh' or workspace['ssh_target']!=data.target
                    or not connections.endpoint(data.workspace,data.target)):
                raise ValueError('SSH 已断开，请重新认证')
            link = connections.links[data.workspace,data.target]
            record,connection = link['record'],link['connection']
            connections.touch((data.workspace,data.target),link)
        value = record['profile']
        source = profiles.browse_script(value,data.path,data.create,data.nearest)
        if value.get('auth')=='password':
            if not connection or connection.is_closed():
                raise ValueError('SSH 已断开，请重新认证')
            output = await ssh.execute(connection,value['python'],source,timeout=20)
        else:
            output = await asyncio.to_thread(profiles.call,value,source,timeout=20)
        return profiles.response(output)

    @app.post('/api/ssh/discard')
    async def discard_ssh(data: dict):
        ticket = data.get('ticket')
        if isinstance(ticket,str):
            ssh_tests.pop(ticket,None)
            connections.discard(ticket)
        return {'ok':True}

    @app.patch('/api/workspaces/{ident}')
    async def edit_workspace(ident: str, data: WorkspaceEdit):
        if data.environment:
            previous = app.state.sessions.workspace(ident)
            if previous['environment']=='ssh' and (data.environment!='ssh' or previous['ssh_target']!=data.ssh_target):
                if evidence.ssh_running(Path(previous['path'])):
                    raise ValueError('SSH 实验运行中，请等待结束或停止实验后再切换目录或执行环境')
        if data.environment == 'opensandbox':
            sandbox_service.require_verified()
        if data.environment=='ssh':
            record = ssh_tests.get(data.ssh_ticket)
            if (not record or record.get('browse_only') or time.time()-record['checked_at']>=600
                    or evidence.ssh_profiles.identifier(record['profile'])!=data.ssh_target):
                raise ValueError('请重新测试 SSH 服务器')
            sessions = app.state.sessions
            workspace = sessions.workspace(ident)
            password = record['profile'].get('auth')=='password'
            if password:
                connection = connections.pending.get(data.ssh_ticket)
                if not connection or connection.is_closed():
                    raise ValueError('SSH 已断开，请重新认证')
            reconnect = (password and workspace['environment']=='ssh' and workspace['ssh_target']==data.ssh_target
                         and data.name is None and data.pinned is None and not connections.endpoint(ident,data.ssh_target))
            with sessions.transaction():
                if not reconnect:
                    sessions.edit_workspace(ident, data.name, data.pinned, data.environment,data.ssh_target)
                evidence.ssh_profiles.save(record,make_default=data.ssh_default)
            if password:
                connections.bind(data.ssh_ticket,workspace,record)
            del ssh_tests[data.ssh_ticket]
            return {'ok':True}
        elif data.ssh_target or data.ssh_ticket:
            raise ValueError('仅 SSH 环境可指定服务器')
        app.state.sessions.edit_workspace(ident, data.name, data.pinned, data.environment,data.ssh_target)
        return {'ok': True}

    @app.post('/api/sandbox/key')
    async def configure_sandbox(request: Request):
        try:
            body = await request.json()
        except ValueError:
            body = None
        key = body.get('key') if isinstance(body, dict) else None
        if not isinstance(key, str) or not re.fullmatch(r'[!-~]{1,4096}', key.strip()):
            raise ValueError('请输入有效的单行 OpenSandbox 密钥')
        result = await sandbox_service.test(candidate=key.strip(), replace=body.get('replace') is True)
        return dict(result, configured=True)

    @app.post('/api/workspaces/{ident}/sandbox/{action}')
    async def sandbox(ident: str, action: Literal['status', 'local', 'health', 'probe', 'acceptance', 'release', 'progress']):
        root = directory(app.state.sessions.workspace(ident)['path'])
        return await sandbox_service.action(root, action)

    @app.delete('/api/workspaces/{ident}')
    async def remove_workspace(ident: str):
        app.state.sessions.remove_workspace(ident)
        return {'ok': True}

    @app.put('/api/workspaces/{ident}/planning')
    async def planning(ident: str, data: Planning):
        app.state.sessions.planning(ident, data)
        return {'ok': True}

    @app.post('/api/workspaces/{ident}/open')
    async def open_workspace(ident: str):
        await asyncio.to_thread(open_directory, app.state.sessions.workspace(ident)['path'])
        return {'ok': True}

    @app.post('/api/sessions')
    async def create(data: Create):
        store = app.state.sessions
        if data.workspace_id and data.workspace:
            raise ValueError('请只指定一个工作区')
        path = store.workspace(data.workspace_id)['path'] if data.workspace_id else data.workspace
        root = await asyncio.to_thread(checked_workspace, path) if path else None
        if data.workspace_id and Path(store.workspace(data.workspace_id)['path']) != root:
            raise ValueError('工作区路径已改变，请重新添加')
        ident = store.create(root, data.title.strip(), data.model, data.effort, data.permission, data.text, data.language)
        return {'id': ident}

    @app.put('/api/sessions/{ident}/workspace')
    async def attach(ident: str, data: Folder):
        root = await asyncio.to_thread(checked_workspace, data.path)
        app.state.sessions.attach(ident, root)
        return {'id': ident}

    @app.patch('/api/sessions/{ident}')
    async def edit(ident: str, data: Edit):
        if not data.title.strip():
            raise ValueError('标题不能为空')
        app.state.sessions.update(ident, data.title.strip(), data.archived, data.pinned)
        return {'ok': True}

    @app.delete('/api/sessions/{ident}')
    async def delete_session(ident: str):
        app.state.sessions.delete(ident)
        return {'ok': True}

    @app.put('/api/sessions/{ident}/settings')
    async def settings(ident: str, data: Settings):
        app.state.sessions.configure(ident, data.model, data.permission, data.effort)
        return {'ok': True}

    @app.put('/api/sessions/{ident}/connection')
    async def connection(ident: str, data: Connection):
        url = connection_url(data.base_url)
        key = data.api_key.get_secret_value().strip()
        if bool(url) != bool(key) or len(key) > 4096 or any(char.isspace() for char in key):
            raise ValueError('自定义连接必须同时提供服务地址和独立 API Key。')
        app.state.sessions.connect_provider(ident, url, key)
        return {'ok': True}

    @app.get('/api/sessions/{ident}/evidence')
    async def overview(ident: str):
        data = await asyncio.to_thread(evidence.snapshot, *session(ident))
        active = app.state.sessions.active.get(ident)
        if active:
            data['liveTiming'] = active.live_timing()
        workspace_id = app.state.sessions.get(ident)['workspace_id']
        decisions = app.state.sessions.download_decisions(workspace_id)
        if data.get('taskId'):
            workspace = app.state.sessions.workspace(workspace_id)
            root = Path(workspace['path'])
            data['compute'] = await asyncio.to_thread(evidence.compute.summary, root, workspace['budget_seconds'])
            started = {run.get('plan_id') for run in data['runs']}
            data['plans'] = [plan if plan.get('plan_id') in started else evidence.compute.availability(plan,data['compute'])
                             for plan in data['plans']]
            if workspace['environment'] in ('opensandbox','ssh'):
                target = workspace['ssh_target'] if workspace['environment']=='ssh' else ''
                data.update(await asyncio.to_thread(evidence.executor.upload_access, root, {}, '', 'summary',target))
        for item in data.get('downloadRequests', []):
            review = item.get('review')
            if review and review['digest'] in decisions:
                review['allowed'] = decisions[review['digest']]
        return check_build(data)

    @app.post('/api/sessions/{ident}/associate-output')
    async def associate_output(ident: str, decision: StageArchive):
        app.state.sessions.editable(ident)
        await asyncio.to_thread(evidence.associate_output, session(ident)[0], decision.digest)
        return {'ok': True}

    @app.post('/api/sessions/{ident}/uploads/grant')
    async def grant_uploads(ident: str, decision: UploadGrant):
        store = app.state.sessions
        if store.get(ident)['workspace_id'] != decision.workspace_id:
            raise ValueError('工作区已改变，请刷新后确认')
        workspace = store.workspace(decision.workspace_id)
        root = session(ident)[0]
        if (workspace['environment']!='ssh' or workspace['ssh_target']!=decision.target
                or evidence.task(root).get('task_id')!=decision.task_id):
            raise ValueError('任务或 SSH 服务器已改变，请刷新后确认')
        evidence.executor.upload_access(root,{},action='task',target=decision.target)
        return {'ok':True}

    @app.post('/api/sessions/{ident}/uploads/revoke')
    async def revoke_uploads(ident: str):
        workspace = app.state.sessions.workspace(app.state.sessions.get(ident)['workspace_id'])
        target = workspace['ssh_target'] if workspace['environment']=='ssh' else ''
        evidence.executor.upload_access(session(ident)[0], {}, action='revoke',target=target)
        return {'ok': True}

    @app.post('/api/sessions/{ident}/downloads/continue')
    async def download_and_continue(ident: str, decision: DownloadContinuation):
        store = app.state.sessions
        row = store.connection(ident)
        if not row['workspace'] or row['workspace_id'] != decision.workspace_id:
            raise ValueError('工作区已改变，请刷新后重新确认')
        prompt = ('Allow this download once and continue. Only retry the approved material, then resume the task.'
                  if decision.language == 'en' else '允许本次下载并继续。仅重试已确认的材料，完成后继续当前任务。')
        store.decide_download(ident, decision.digest, True)
        store.start(ident, prompt, decision.language)
        return {'queued': True}

    @app.post('/api/sessions/{ident}/downloads/{digest}')
    async def decide_download(ident: str, digest: str, allow: bool):
        app.state.sessions.decide_download(ident, digest, allow)
        return {'ok': True}

    def workspace_path(ident):
        return Path(app.state.sessions.workspace(ident)['path'])

    @app.get('/api/workspaces/{ident}/evidence')
    async def workspace_overview(ident: str):
        return check_build(await asyncio.to_thread(evidence.snapshot, workspace_path(ident)))

    @app.get('/api/workspaces/{ident}/logs/{run_id}/{channel}')
    async def workspace_log(ident: str, run_id: str, channel: str):
        return await asyncio.to_thread(evidence.logs, workspace_path(ident), run_id, channel)

    @app.get('/api/sessions/{ident}/logs/{run_id}/{channel}')
    async def log(ident: str, run_id: str, channel: str):
        return await asyncio.to_thread(evidence.logs, session(ident)[0], run_id, channel)

    @app.post('/api/sessions/{ident}/runs/{run_id}/{action}')
    async def control(ident: str, run_id: str, action: str):
        if action not in ('attach', 'cancel'):
            raise ValueError('不支持的实验操作')
        result = await asyncio.to_thread(evidence.control_run, session(ident)[0], run_id, action == 'cancel')
        return {'ok': True, 'cancelled': bool(result.get('cancelled'))}

    @app.post('/api/sessions/{ident}/unblock')
    async def unblock(ident: str, digest: Annotated[str, Field(pattern='^[a-f0-9]{64}$')]):
        app.state.sessions.editable(ident)
        await asyncio.to_thread(evidence.command, session(ident)[0], ['unblock','--confirm','--expected-sha256',digest,
                                                                    '--reason','Owner reviewed the blocker in Studio'])
        return {'ok': True}

    @app.post('/api/sessions/{ident}/claims')
    async def add_claim(ident: str, data: Claim):
        await asyncio.to_thread(evidence.command, session(ident)[0],
                                ['claim', f'--id={data.id}', f'--description={data.description}', '--type', data.kind])
        return {'ok': True}

    @app.post('/api/sessions/{ident}/plans/continue')
    async def approve_and_continue(ident: str, decision: PlanContinuation):
        store = app.state.sessions
        row = store.editable(ident)
        if not row['workspace'] or row['workspace_id'] != decision.workspace_id:
            raise ValueError('工作区已改变，请刷新后重新确认')
        if decision.plan_id == 'all':
            if decision.fixed:
                raise ValueError('固定样本数量需要逐项确认')
            arguments = ['task-plan','--approve',decision.digest]
        else:
            arguments = ['approve-plan',decision.plan_id,'--expected-sha256',decision.digest]
            if decision.fixed:
                arguments.append('--fixed-blocks')
        if decision.language == 'en':
            target = 'the reviewed batch' if decision.plan_id == 'all' else decision.plan_id
            prompt = f'Confirm and continue {target}. Check approval and remaining budget first. Do not repeat completed work or run changed plans without review.'
        else:
            target = '本批待审计划' if decision.plan_id == 'all' else decision.plan_id
            prompt = f'确认并继续执行{target}。先核对审批状态和剩余预算，不重复已完成的实验，方案变化时重新确认。'
        store.start(ident,prompt,decision.language,owner_action=arguments)
        return {'queued': True}

    @app.post('/api/sessions/{ident}/task-plan/approve')
    async def approve_task(ident: str, digest: str):
        app.state.sessions.editable(ident)
        if not re.fullmatch('[a-f0-9]{64}', digest):
            raise ValueError('无效任务计划摘要')
        workspace = app.state.sessions.workspace(app.state.sessions.get(ident)['workspace_id'])
        await asyncio.to_thread(evidence.command, session(ident)[0], ['task-plan', '--approve', digest],workspace=workspace)
        return {'ok': True}

    @app.post('/api/sessions/{ident}/plans/{plan_id}/approve')
    async def approve(ident: str, plan_id: str, digest: Annotated[str, Field(pattern='^[a-f0-9]{64}$')] = '',
                      decline: bool = False, fixed: bool = False):
        app.state.sessions.editable(ident)
        if not digest or not re.fullmatch('plan-[0-9a-f]{12}', plan_id):
            raise ValueError('无效实验计划')
        arguments = ['approve-plan', plan_id, '--expected-sha256', digest]
        if decline:
            arguments.append('--decline')
        if fixed:
            arguments.append('--fixed-blocks')
        workspace = app.state.sessions.workspace(app.state.sessions.get(ident)['workspace_id'])
        await asyncio.to_thread(evidence.command, session(ident)[0], arguments, workspace=workspace)
        return {'ok': True}

    @app.post('/api/sessions/{ident}/stages/{key}/archive')
    async def archive(ident: str, key: str, data: StageArchive):
        app.state.sessions.editable(ident)
        return await asyncio.to_thread(evidence.archive_stage, session(ident)[0], key, data.digest)

    @app.get('/api/sessions/{ident}/file')
    async def file(ident: str, name: str, download: bool = False, inline: bool = False):
        return await serve_file(session(ident)[0], name, download, inline)

    @app.get('/api/workspaces/{ident}/file')
    async def workspace_file(ident: str, name: str, download: bool = False, inline: bool = False):
        return await serve_file(workspace_path(ident), name, download, inline)

    async def serve_file(root, name, download, inline):
        path = await asyncio.to_thread(evidence.artifact, root, name)
        if download:
            return FileResponse(path, filename=path.name, media_type='application/octet-stream')
        if inline and path.suffix.lower() == '.pdf':
            return FileResponse(path, filename=path.name, media_type='application/pdf', content_disposition_type='inline')
        if path.suffix.lower() in {'.png', '.jpg', '.jpeg', '.webp', '.gif'}:
            return FileResponse(path)

        def preview():
            with path.open('rb') as handle:
                content = handle.read(512 * 1024 + 1)
            binary = b'\0' in content or path.suffix.lower() == '.pdf'
            text = '' if binary else content[:524288].decode('utf-8-sig', errors='replace')
            result = {'text': text, 'binary': binary, 'truncated': len(content) > 524288}
            if text and path.suffix.lower() in ('.csv', '.tsv'):
                delimiter = '\t' if path.suffix.lower() == '.tsv' else ','
                try:
                    reader = csv.reader(io.StringIO(text, newline=''), delimiter=delimiter, strict=True)
                    rows = list(islice(reader, 202))
                    if result['truncated'] and len(rows) <= 201 and rows:
                        rows.pop()
                    result['limited'] = len(rows) > 201 or any(len(row) > 50 for row in rows)
                    result['rows'] = [row[:50] for row in rows[:201]]
                except csv.Error:
                    result['tableError'] = True
            return result
        return await asyncio.to_thread(preview)

    @app.websocket('/api/sessions/{ident}/chat')
    async def chat(socket: WebSocket, ident: str):
        store = app.state.sessions
        if not trusted(socket.headers, True):
            await socket.close(code=1008)
            return
        try:
            row = store.get(ident)
            if row['archived']:
                raise ValueError('请先恢复归档会话')
            workspace = row['workspace']
        except ValueError:
            await socket.close(code=1008)
            return
        await socket.accept()
        queue = asyncio.Queue()
        store.listeners.setdefault(ident, set()).add(queue)
        queue.put_nowait(store.snapshot(ident))

        async def send():
            while True:
                await socket.send_json(await queue.get())

        writer = asyncio.create_task(send())
        try:
            while not writer.done():
                try:
                    message = await socket.receive_json()
                    if not isinstance(message, dict):
                        raise ValueError('无效消息')
                    kind = message.get('type')
                    turn = store.active.get(ident)
                    if kind=='resume_task':
                        digest = message.get('digest')
                        if (not workspace or workspace != store.get(ident)['workspace'] or not isinstance(digest,str)
                                or not re.fullmatch('[a-f0-9]{64}',digest)):
                            raise ValueError('恢复请求已失效，请刷新后重新确认')
                        language = message.get('language','')
                        text = ('Resume the task. Check inputs, environment and remaining budget first. Replan if necessary, '
                                'continue only within existing approvals and do not repeat completed work.' if language=='en' else
                                '恢复复现任务。先复查材料、环境和剩余预算，必要时重新规划，仅在已有授权范围内继续，不重复已完成的实验。')
                        store.start(ident,text,language,owner_action=['unblock','--confirm','--expected-sha256',digest,
                                    '--reason','Owner confirmed resume and recheck in Studio chat'])
                    elif kind == 'prompt' and isinstance(message.get('text'), str):
                        if workspace != store.get(ident)['workspace']:
                            raise ValueError('工作区已改变，请刷新会话后再发送')
                        if workspace:
                            await asyncio.to_thread(evidence.task, Path(workspace))
                        store.start(ident, message['text'], message.get('language',''))
                    elif kind == 'interrupt' and turn:
                        await turn.stop(message.get('runs'), message.get('turnId'))
                    elif kind == 'permission' and turn and isinstance(message.get('id'), str):
                        turn.reply(message)
                    else:
                        raise ValueError('当前会话无法执行该操作')
                except (ValueError, OSError) as exc:
                    queue.put_nowait({'type': 'warning', 'text': str(exc)})
        except WebSocketDisconnect:
            pass
        finally:
            store.listeners[ident].discard(queue)
            if not store.listeners[ident]:
                del store.listeners[ident]
            writer.cancel()
            with suppress(asyncio.CancelledError, WebSocketDisconnect, OSError):
                await writer

    app.mount('/', StaticFiles(directory=DIST, html=True, check_dir=False))
    return app
