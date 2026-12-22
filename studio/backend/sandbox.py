import asyncio
from importlib import import_module
import os
from pathlib import Path
import tempfile
import time


executor = import_module('plugins.claude-code.runtime.paperexec_plugin.executor')
CACHE_SECONDS = 300
FIELDS = ('cpu', 'gpu', 'gpu_devices', 'gpu_status', 'acceleration', 'accelerated_devices',
          'memory_available', 'memory_limit', 'disk_free', 'platform', 'python')
MESSAGES = {
    'sdk': '缺少或无法加载远程执行组件，请在 Studio 环境中安装 studio/requirements-sandbox.txt。',
    'credentials': '未找到有效的沙盒凭据，请配置 OpenSandbox API Key。',
    'auth': '沙盒凭据验证失败，请检查或更换 OpenSandbox API Key。',
    'forbidden': '服务拒绝了此操作，请确认凭据是否有相应权限。',
    'network': '无法连接沙盒服务，请检查网络和服务状态后重试。',
    'timeout': '操作超时，请稍后重试。',
    'capacity': '沙盒资源或配额不足，请稍后重试或联系管理员。',
    'limit': '服务限制了请求频率或实例数量，请稍后重试。',
    'image': '无法使用指定镜像，请联系管理员检查运行镜像。',
    'create': '未能创建或启动沙盒，请检查服务容量、镜像和实例状态。',
    'resources': '无法读取实例资源，请检查镜像中的 Python 3 和工作目录。',
    'upload': '测试文件上传或校验失败，请检查实例的文件服务和写入权限。',
    'execute': '测试程序运行失败，请检查实例中的 Python 环境。',
    'download': '测试结果回传或校验失败，请检查实例文件服务。',
    'release': '未确认沙盒已释放，请联系管理员核对实例状态或等待自动回收。',
    'busy': '另一个环境操作正在进行，请稍后重试。',
    'in_use': '当前用户仍有远程任务或保留的实例，请先结束任务并释放空闲沙盒。',
    'changed': '凭据文件已变化，请重新打开执行环境后再试。',
    'expired': '未找到当前配置的有效测试结果，请重新测试环境。',
    'no_idle': '此任务已没有可释放的空闲实例，请重新打开执行环境。',
    'save': '无法安全保存凭据，请检查当前用户目录的写入权限。',
}


class Problem(Exception):
    def __init__(self, stage, code, status=None):
        super().__init__(MESSAGES[code])
        self.data = dict(stage=stage, code=code, detail=MESSAGES[code], http_status=status)


def classify(stage, exc):
    if isinstance(exc, executor.ReleaseError) or stage == 'release':
        return Problem('release', 'release')
    status = None
    for _ in range(6):
        if isinstance(exc, executor.CredentialError):
            return Problem(stage, 'credentials')
        if isinstance(exc, ImportError):
            return Problem(stage, 'sdk')
        if isinstance(exc, (TimeoutError, asyncio.TimeoutError)) or 'timeout' in type(exc).__name__.lower():
            return Problem(stage, 'timeout')
        if isinstance(exc, ConnectionError) or type(exc).__name__ in ('ConnectError', 'NetworkError'):
            return Problem(stage, 'network')
        code = getattr(getattr(exc, 'error', None), 'code', '')
        number = getattr(exc, 'status_code', None)
        if isinstance(number, int) and 400 <= number < 600:
            status = int(number)
        if status in (401, 403, 408, 429, 504):
            return Problem(stage, {401:'auth', 403:'forbidden', 408:'timeout', 429:'limit', 504:'timeout'}[status], status)
        if code in ('POOL_EMPTY', 'INSUFFICIENT_RESOURCES', 'QUOTA_EXCEEDED', 'RESOURCE_EXHAUSTED'):
            return Problem(stage, 'capacity', status)
        if code in ('IMAGE_NOT_FOUND', 'IMAGE_PULL_FAILED', 'INVALID_IMAGE'):
            return Problem(stage, 'image', status)
        cause = exc.__cause__ or exc.__context__
        if not cause or cause is exc:
            break
        exc = cause
    return Problem(stage, stage if stage in MESSAGES else 'network', status)


def revision():
    try:
        stat = (executor.HOME / 'opensandbox.key').stat()
    except FileNotFoundError:
        return None
    return executor.DOMAIN, executor.IMAGE, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def ensure_unused():
    leases = executor.HOME / 'leases'
    for path in leases.glob('*.lock'):
        try:
            with executor.lock(path, timeout=0):
                pass
        except TimeoutError:
            raise Problem('save', 'in_use') from None
    for path in leases.glob('*.json'):
        lease = executor.read_json(path, {})
        if not isinstance(lease, dict) or not isinstance(lease.get('expires'), (float, int)) or lease['expires'] > time.time():
            raise Problem('save', 'in_use')


def save_key(candidate, original):
    home = executor.HOME
    target = home / 'opensandbox.key'
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    if home.resolve() != home or target.is_symlink():
        raise Problem('save', 'save')
    with executor.lock(home / 'credentials.lock', timeout=0):
        ensure_unused()
        if revision() != original:
            raise Problem('save', 'changed')
        descriptor, name = tempfile.mkstemp(dir=home, prefix='.sandbox-')
        try:
            with os.fdopen(descriptor, 'w', encoding='ascii') as stream:
                stream.write(candidate)
                stream.flush()
                os.fsync(stream.fileno())
            if original is None:
                os.link(name, target)
            else:
                os.replace(name, target)
        finally:
            Path(name).unlink(missing_ok=True)


def resources(facts, observed, source):
    return dict({key: facts.get(key) for key in FIELDS}, checked_at=observed,
                valid_until=observed + CACHE_SECONDS, source=source)


class SandboxService:
    def __init__(self, active):
        self.active = active
        self.stage = None
        self.snapshot = None
        self.version = None

    def status(self, root):
        state = executor.settings()
        lease = executor.idle_lease(root)
        if self.version != revision() or not state['sdk']:
            self.snapshot = None
        snapshot = self.snapshot
        if lease.get('resources') and lease.get('observed_at', 0) > (snapshot or {}).get('checked_at', 0):
            snapshot = resources(lease['resources'], lease['observed_at'], 'idle')
            snapshot['valid_until'] = min(snapshot['valid_until'], lease['expires'])
        return dict(state, idle=bool(lease), snapshot=snapshot)

    def require_verified(self):
        if self.stage:
            raise Problem('health', 'busy')
        if not self.snapshot or self.snapshot['valid_until'] <= time.time() or self.version != revision():
            raise Problem('health', 'expired')

    def check_rotation(self):
        if self.active():
            raise Problem('save', 'in_use')
        ensure_unused()

    async def test(self, acceptance=True, candidate=None, replace=False):
        if self.stage:
            raise Problem('health', 'busy')
        step = 'health'

        def progress(stage):
            nonlocal step
            self.stage = stage
            if stage != 'release':
                step = stage

        progress('health')
        try:
            original = revision()
            if candidate is not None:
                if replace != (original is not None):
                    raise Problem('save', 'changed')
                self.check_rotation()
            elif not original:
                raise Problem('health', 'credentials')
            if not executor.settings()['sdk']:
                raise Problem('health', 'sdk')
            if not await asyncio.to_thread(executor.healthy):
                raise Problem('health', 'network')
            facts = await asyncio.wait_for(executor.probe(acceptance, candidate, progress), 60)
            if revision() != original:
                raise Problem('save', 'changed')
            if candidate is not None:
                progress('save')
                self.check_rotation()
                save_key(candidate, original)
            result = resources(facts, time.time(), 'acceptance' if acceptance else 'probe')
            if acceptance:
                self.version = revision()
                self.snapshot = result
            return dict(result, executor='opensandbox', accepted=acceptance, authenticated=True, released=True)
        except Problem:
            if candidate is None:
                self.snapshot = None
            raise
        except Exception as exc:
            if candidate is None:
                self.snapshot = None
            raise classify(step, exc) from None
        finally:
            self.stage = None

    async def action(self, root, action):
        if action == 'local':
            facts = await asyncio.to_thread(executor.resources.observe, root, check_gpu=True)
            return dict(facts, executor='local')
        if action == 'progress':
            return {'stage': self.stage}
        if action in ('status', 'health'):
            if action == 'health':
                online = await asyncio.to_thread(executor.healthy)
                return dict(self.status(root), healthy=online)
            return self.status(root)
        if action == 'release':
            try:
                path = executor.lease_path(root)
                with executor.lock(path.with_suffix('.lock'), timeout=0):
                    if not executor.idle_lease(root):
                        raise Problem('release', 'no_idle')
                    await asyncio.wait_for(executor.release(root, path), 20)
                return {'released': True}
            except Problem:
                raise
            except Exception:
                raise Problem('release', 'release') from None
        return await self.test(acceptance=action == 'acceptance')
