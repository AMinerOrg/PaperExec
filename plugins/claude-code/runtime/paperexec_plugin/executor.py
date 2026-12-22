"""Optional OpenSandbox execution. Credentials and owned leases stay outside tasks."""
from __future__ import annotations

import asyncio
from datetime import timedelta
import hashlib
import io
from importlib.util import find_spec
import json
import logging
import os
from pathlib import Path
import re
import shlex
import sys
import tempfile
import time
from urllib.request import build_opener, ProxyHandler

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from paperexec_plugin import compute, dependencies, resources
    from paperexec_plugin.storage import config, lock, read_json, relative_output, write_json
else:
    from . import compute, dependencies, resources
    from .storage import config, lock, read_json, relative_output, write_json


HOME = Path.home() / '.paperexec'
DOMAIN = os.getenv('PAPEREXEC_SANDBOX_DOMAIN', '').strip()
if not re.fullmatch(r'[A-Za-z0-9.-]+(?::[0-9]{1,5})?', DOMAIN):
    DOMAIN = ''
IMAGE = os.getenv('PAPEREXEC_SANDBOX_IMAGE') or os.getenv('PAPEREXEC_SCIENCE_IMAGE') or 'sandbox-runtime:latest'
LIMIT = 100 * 1024**2
MATERIAL_LIMIT = 100 * 1024**3
CHUNK_BYTES = 4 * 1024**2
WORK = '/workspace'
IDLE_SECONDS = 600


class CredentialError(ValueError):
    pass


class ReleaseError(ValueError):
    pass


def settings():
    return {'domain': DOMAIN, 'image': IMAGE, 'sdk': find_spec('opensandbox') is not None,
            'configured': (HOME / 'opensandbox.key').is_file()}


def template_module():
    if __name__ == '__main__':
        from paperexec_plugin import environment_templates
    else:
        from . import environment_templates
    return environment_templates


def configured_image(profile):
    if os.getenv('PAPEREXEC_SANDBOX_IMAGE'):
        return os.environ['PAPEREXEC_SANDBOX_IMAGE']
    science = os.getenv('PAPEREXEC_SCIENCE_IMAGE') or IMAGE
    torch = os.getenv('PAPEREXEC_TORCH_CPU_IMAGE')
    return torch if profile == 'torch-cpu' and torch else science


def image_for(root, profile=None, constraints=()):
    if os.getenv('PAPEREXEC_SANDBOX_IMAGE'):
        return os.environ['PAPEREXEC_SANDBOX_IMAGE']
    templates = template_module()
    data = templates.registry() if os.getenv('PAPEREXEC_DISABLE_TEMPLATES') != '1' else {'templates':{},'active':{}}
    if not data['templates'] and not os.getenv('PAPEREXEC_TORCH_CPU_IMAGE'):
        return configured_image('science')
    if profile is None:
        existing = idle_lease(root).get('image')
        if existing in (configured_image('science'), configured_image('torch-cpu')):
            return existing
        if existing and existing.startswith(templates.PREFIX) and templates.verified(data,existing[len(templates.PREFIX):]):
            return existing
        selection = read_json(root / '.reprostate/plugin/image-profile.json', {})
        profile = selection.get('profile')
        constraints = selection.get('requires_python',[])
        if not profile:
            files = dependencies.discover(root)
            profile = dependencies.profile(files)
            constraints = [item['python'] for item in files if item.get('python')]
    return templates.select(data,profile,constraints) or configured_image(profile)


def connection(candidate=None):
    if not DOMAIN:
        raise ValueError('Set PAPEREXEC_SANDBOX_DOMAIN to the trusted OpenSandbox host:port')
    try:
        from opensandbox.config.connection import ConnectionConfig
    except ImportError:
        raise ImportError('Install opensandbox==0.1.15 in the CLI interpreter') from None
    key = HOME / 'opensandbox.key'
    try:
        secret = candidate if candidate is not None else key.read_text(encoding='utf-8-sig').strip()
    except (OSError, UnicodeError):
        raise CredentialError('Cannot read the dedicated OpenSandbox key') from None
    if not secret or not re.fullmatch(r'[!-~]{1,4096}', secret):
        raise CredentialError('Configure a dedicated key in ~/.paperexec/opensandbox.key')
    logger = logging.getLogger('opensandbox')
    if not logger.handlers:
        logger.addHandler(logging.NullHandler())
    logger.propagate = False
    return ConnectionConfig(domain=DOMAIN, protocol='http', api_key=secret, use_server_proxy=True,
                            disable_metrics=True, request_timeout=timedelta(seconds=15))


def cache_volume(writer=False):
    name = os.getenv('PAPEREXEC_CACHE_VOLUME')
    if not name:
        return []
    if not re.fullmatch('[a-z0-9][a-z0-9-]{0,61}[a-z0-9]',name):
        raise ValueError('Invalid managed material volume name')
    from opensandbox.models.sandboxes import PVC, Volume
    return [Volume(name='public-materials', mount_path='/repro-objects', read_only=not writer,
                   pvc=PVC(claim_name=name, create_if_not_exists=False, delete_on_sandbox_termination=False))]


async def create(seconds, candidate=None, *, writer=False, image=None):
    from opensandbox import Sandbox
    options = dict(entrypoint=['sleep', 'infinity'], resource={'cpu': '2', 'memory': '4Gi'},
                   timeout=timedelta(seconds=seconds), volumes=cache_volume(writer) or None,
                   connection_config=connection(candidate))
    if image and image.startswith(template_module().PREFIX):
        return await template_module().restore(image, options)
    return await Sandbox.create(image=image or IMAGE, **options)


async def reconnect(ident):
    options = connection()
    from opensandbox import Sandbox
    return await Sandbox.connect(ident, connection_config=options, connect_timeout=timedelta(seconds=10))


async def inspect_instance(box):
    script = Path(resources.__file__).read_text(encoding='utf-8')
    result = await box.commands.run('mkdir -p /workspace && python3 -I -c ' + shlex.quote(script) + ' /workspace')
    if result.exit_code != 0:
        raise ValueError('Resource probe failed')
    facts = json.loads(''.join(message.text for message in result.logs.stdout))
    facts['cpu'] = min(facts['cpu'] or 2, 2)
    if not facts['memory_limit']:
        facts['memory_available'] = None
    return facts


async def probe(acceptance=False, candidate=None, progress=None, *, image=None):
    if progress:
        progress('create')
    if image:
        image = await template_module().available_source(image)
    box = await create(90, candidate, image=image)
    try:
        if not acceptance:
            if progress:
                progress('resources')
            return await inspect_instance(box)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            script = root / 'check.py'
            script.write_text("from pathlib import Path; Path('total.txt').write_text(str(sum(range(10))))", encoding='ascii')
            spec = {'inputs': {script.name: fingerprint(script)}, 'outputs': ['total.txt']}
            code = await transfer(box, root, spec, ['python3', script.name], time.time() + 40, io.BytesIO(), io.BytesIO(), progress)
            if code or (root / 'total.txt').read_bytes() != b'45':
                raise ValueError('Synthetic CPU result did not match')
            return spec['resources']
    finally:
        if progress:
            progress('release')
        try:
            try:
                await asyncio.wait_for(box.kill(), 10)
            finally:
                await asyncio.wait_for(box.close(), 5)
        except Exception as exc:
            raise ReleaseError('Temporary instance cleanup not confirmed') from exc


def healthy():
    if not DOMAIN:
        return False
    try:
        with build_opener(ProxyHandler({})).open(f'http://{DOMAIN}/health', timeout=4) as response:
            return json.loads(response.read(4096)).get('status') == 'healthy'
    except (OSError, ValueError, AttributeError):
        return False


def inspect(root, action):
    if action == 'local':
        return {'executor': 'local', **resources.observe(root)}
    if action == 'status':
        return dict(settings(), image=image_for(root), idle=has_idle_lease(root))
    if action == 'health':
        return dict(settings(), image=image_for(root), healthy=healthy(), idle=has_idle_lease(root))
    image = image_for(root)
    if action == 'probe':
        idle = idle_lease(root)
        if idle.get('image', IMAGE) == image and idle.get('resources') and time.time()-idle.get('observed_at',0) < 60:
            return dict(idle['resources'], executor='opensandbox', authenticated=True, released=False, accepted=False)
    try:
        facts = asyncio.run(asyncio.wait_for(probe(action == 'acceptance', image=image), 60))
        return dict(facts, executor='opensandbox', authenticated=True, released=True, accepted=action == 'acceptance')
    except Exception as exc:
        raise ValueError(f'OpenSandbox probe failed ({type(exc).__name__}); check SDK, connection and dedicated key') from None


def lease_path(root):
    token = hashlib.sha256((str(root.resolve()) + '\0' + config(root)['task_id']).encode()).hexdigest()
    return HOME / 'leases' / (token + '.json')


def workdir(root):
    return WORK + '/tasks/' + lease_path(root).stem[:24]


def instance_tag(ident):
    return hashlib.sha256(ident.encode()).hexdigest()


async def checkout(path, ttl, owner, *, expected=None, image=None):
    image = image or IMAGE
    with lock(HOME / 'credentials.lock', timeout=2):
        lease = read_json(path, {})
        if lease.get('expires', 0) <= time.time():
            lease = {}
        if lease and lease.get('state') != 'idle':
            raise ValueError('A prior instance needs release')
        existing = bool(lease)
        if expected and (not existing or instance_tag(lease['id']) != expected):
            raise ValueError('Task environment expired before checkout')
        if existing and lease.get('image', 'sandbox-runtime:latest') != image:
            raise ValueError('Release the idle instance before switching images')
        if not existing:
            image = await template_module().available_source(image)
        box = await reconnect(lease['id']) if existing else await create(ttl, image=image)
        try:
            if lease:
                await box.renew(timedelta(seconds=ttl))
            lease.update(id=box.id, image=image, state='running', expires=time.time()+ttl, run=owner)
            write_json(path, lease)
            return box, lease
        except BaseException:
            try:
                if not existing:
                    await box.kill()
            finally:
                await box.close()
            raise


async def park(box, path, lease):
    await box.renew(timedelta(seconds=IDLE_SECONDS))
    lease.update(state='idle', expires=time.time()+IDLE_SECONDS)
    write_json(path, lease)


def check_request(root, request_id):
    if request_id is None:
        return
    if not re.fullmatch(r'[a-zA-Z0-9_-]{1,80}',request_id):
        raise ValueError('Use a short stable --request-id with letters, digits, underscores or hyphens')
    for directory in (root/'.reprostate/runs').glob('run-*'):
        if not re.fullmatch(r'run-\d+',directory.name) or directory.resolve()!=directory:
            continue
        info = read_json(directory/'execution-info.json',{})
        if info.get('request_id')==request_id:
            raise ValueError(f'REQUEST_REGISTERED: {directory.name} already owns this request. Inspect jobs and its manifest before deciding on a new attempt.')


def upload_selection(root, names, listing=None, selection=None):
    if not listing:
        if selection:
            raise ValueError('Use --upload-slice with --upload-list')
        return names, names
    path = root / transfer_path(root, listing, True)
    if path.stat().st_size > 65536:
        raise ValueError('Use an upload list up to 64 KiB')
    entries = json.loads(path.read_bytes())
    if (not isinstance(entries,list) or not 1<=len(entries)<=1000 or
            not all(isinstance(name,str) and name and name.isprintable() for name in entries)):
        raise ValueError('Upload list must be a JSON array of up to 1000 workspace file names')
    entries = [relative_output(root,name) for name in entries]
    if len(set(entries)) != len(entries):
        raise ValueError('Duplicate upload list entries')
    selected = entries
    if selection is not None:
        if not re.fullmatch(r'[0-9]{1,4}:[0-9]{1,4}', selection):
            raise ValueError('Use a zero-based --upload-slice START:END')
        start, stop = map(int, selection.split(':'))
        if not 0<=start<stop<=len(entries):
            raise ValueError('Upload slice outside list')
        selected = entries[start:stop]
    return [*names,*selected], [*names,*entries]


def dataset_inputs(root,listing):
    names, _ = upload_selection(root,[],listing)
    return upload_manifest(root,names,review=True)


def validate_ssh_script(command, inputs):
    command = command[1:] if command[:1]==['--'] else command
    if len(command)>1 and command[1].endswith('.py') and Path(command[1]).as_posix() not in inputs:
        raise ValueError('Declare the current SSH script with --upload before running')


def upload_manifest(root, names, *, review=False):
    inputs = list(dict.fromkeys(transfer_path(root, name, True) for name in names))
    if not review and len(inputs) > 100:
        raise ValueError('Upload set exceeds 100 files')
    digests = {}
    ordinary = 0
    for name in inputs:
        size = (root / name).stat().st_size
        digest = fingerprint(root / name)
        if size > LIMIT:
            if digest != registered_digest(root, name, size):
                raise ValueError('Material changed; verify its registration before uploading')
        else:
            ordinary += size
        digests[name] = digest
    if not review and ordinary > 500 * 1024**2:
        raise ValueError('Ordinary uploads exceed 500 MiB')
    return digests


def registered_digest(root, name, size):
    if size <= MATERIAL_LIMIT:
        for item in read_json(root / 'materials/manifest.json', {}).get('items', []):
            if (item.get('path') == name and item.get('kind') in ('dataset', 'model') and item.get('status') == 'ready'
                    and item.get('size') == size and item.get('location') != 'remote' and not item.get('directory')):
                return item.get('sha256')
    return None


def generated_script(root, name, known=None):
    if known is None:
        known = read_json(HOME/'provenance'/lease_path(root).name,{}).get(name)
    return (isinstance(known,dict) and known.get('source')=='generated'
            and known.get('sha256')==fingerprint(root / transfer_path(root,name,True)))


def remember_script(root, name):
    file = root / transfer_path(root, name, True)
    managed = file.suffix.lower() in {'.py', '.r', '.jl', '.sh', '.json', '.yaml', '.yml', '.toml', '.ini', '.cfg'}
    if not managed and not re.fullmatch(r'(requirements|constraints)[\w.-]*\.txt', file.name, re.I):
        return
    if file.stat().st_size > 262144 or re.search(r'(?i)credential|secret|password|token|\.env\b', name):
        return
    content = file.read_bytes()
    if b'\x00' in content or re.search(rb'(?i)private key|password|api[_-]?key|secret|bearer\s|access[_-]?token|sk-[\w-]{16,}', content):
        return
    remember_input(root, name, hashlib.sha256(content).hexdigest(),generated=True)


def remember_input(root, name, digest, *, generated=False):
    path = HOME / 'provenance' / lease_path(root).name
    with lock(path.with_suffix('.lock')):
        records = read_json(path, {})
        records[name] = dict(source='generated',sha256=digest) if generated else digest
        write_json(path, records)


def upload_access(root, inputs, origin='', action='check', target=''):
    path = HOME / 'uploads' / lease_path(root).name
    domain = DOMAIN
    if target:
        if not re.fullmatch('[0-9a-f]{64}',target):
            raise ValueError('Invalid SSH destination')
        domain = 'ssh:'+target
        path = path.parent / target / path.name
    with lock(path.with_suffix('.lock')):
        if action == 'revoke':
            path.unlink(missing_ok=True)
            return {}
        grants = read_json(path, {})
        if grants.get('domain') != domain or grants.get('expires', 0) <= time.time():
            grants = dict(domain=domain, expires=time.time()+86400, files={}, once={})
        files = grants['files']
        if action == 'summary':
            return dict(uploadGrants=len(files), managedUploads=bool(grants.get('managed')),
                        uploadExpires=grants['expires'], uploadFiles=sorted(files))
        if action == 'managed':
            return bool(grants.get('managed'))
        if action == 'count':
            return len(files)
        known = read_json(HOME / 'provenance' / path.name, {}) if grants.get('managed') else {}
        known = {name:entry.get('sha256') if isinstance(entry,dict) else entry for name,entry in known.items()}
        pending = {name: value for name, value in inputs.items() if files.get(name) != value and known.get(name) != value}
        ticket = hashlib.sha256(json.dumps([origin, inputs], sort_keys=True).encode()).hexdigest()
        if action == 'check':
            return pending
        if action == 'task':
            grants['managed'] = True
            files.update(inputs)
        elif action == 'once':
            grants['once'][ticket] = time.time() + 300
        elif action == 'consume':
            if not pending:
                return {}
            if grants['once'].pop(ticket, 0) <= time.time():
                raise ValueError('Upload manifest changed or permission expired; request approval again')
        else:
            raise ValueError('Invalid upload decision')
        write_json(path, grants)
        return {}


def idle_lease(root):
    try:
        lease = read_json(lease_path(root), {})
        if (isinstance(lease, dict) and lease.get('state') == 'idle'
                and lease.get('id') and float(lease.get('expires', 0)) > time.time()):
            return lease
    except (OSError, ValueError, TypeError):
        pass
    return {}


def has_idle_lease(root):
    return bool(idle_lease(root))


async def release(root, path):
    lease = read_json(path, {})
    if not lease:
        return
    if '.' in (__package__ or ''):
        from ..paperexec.portable import pid_alive
        from ..paperexec.job_worker import process_identity
    else:
        from paperexec.portable import pid_alive
        from paperexec.job_worker import process_identity
    if re.fullmatch('run-[0-9]+', lease.get('run', '')):
        directory = root / '.reprostate/runs' / lease['run']
        job = read_json(directory / 'job.json', {})
        if job.get('pid') and pid_alive(job['pid']) and process_identity(job['pid']) == job.get('process_identity'):
            raise ValueError('Running worker owns the lease')
    box = await reconnect(lease['id'])
    try:
        await box.kill()
        if re.fullmatch('run-[0-9]+', lease.get('run', '')):
            directory = root / '.reprostate/runs' / lease['run']
            state = read_json(directory / 'remote.json', {})
            if state.get('instance') == lease['id'] and directory.resolve() == directory:
                write_json(directory / 'remote.json', dict(state, state='released'))
                if not (directory / 'exitcode').exists() and (directory / 'job.json').is_file():
                    (directory / 'exitcode').write_text('125', encoding='ascii')
        path.unlink(missing_ok=True)
    finally:
        await box.close()


def sandbox_command(args):
    root = Path(args.workspace).resolve()
    if args.action in ('release','finish'):
        lease = lease_path(root)
        with lock(lease.with_suffix('.lock'), timeout=1):
            try:
                asyncio.run(asyncio.wait_for(release(root, lease), 20))
            except Exception as exc:
                raise ValueError(f'Release not confirmed ({type(exc).__name__}); retry or check TTL') from None
        if args.action == 'finish':
            upload_access(root,{},action='revoke')
        result = {'released': True}
    else:
        result = inspect(root, args.action)
    print(json.dumps(result))
    return 0


def transfer_path(root, name, upload):
    relative = relative_output(root, name)
    path = root / relative
    if (any(part.startswith('.') or ':' in part or chr(92) in part for part in Path(relative).parts)
            or path.resolve() != path or path.is_symlink() or path.is_relative_to(HOME.resolve())
            or path.suffix.lower() in {'.pem', '.key', '.pfx', '.p12'}):
        raise ValueError('Transfer requires a non-hidden regular workspace file, not a link or credential')
    if upload:
        if not path.is_file() or (path.stat().st_size > LIMIT and not registered_digest(root, relative, path.stat().st_size)):
            raise ValueError('Uploads above 100 MiB require a registered dataset or model')
    elif path.exists():
        raise ValueError('Remote outputs must use new file names')
    return relative


def fingerprint(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(65536), b''):
            digest.update(chunk)
    return digest.hexdigest()


class LocalExecutor:
    name = 'local'

    def worker(self, directory, command, timeout):
        script = Path(__file__).resolve().parents[1] / 'paperexec/job_worker.py'
        return [sys.executable, str(script), str(directory / 'exitcode'), str(timeout), *command]


class OpenSandboxExecutor:
    name = 'opensandbox'

    def __init__(self, root, args):
        from paperexec.cli import _redact_command
        if _redact_command(args.command) != args.command:
            raise ValueError('Do not send credentials in remote commands')
        if not all((settings()['sdk'], settings()['configured'])):
            raise ValueError('OpenSandbox needs opensandbox==0.1.15 and ~/.paperexec/opensandbox.key; no local fallback')
        inputs = upload_manifest(root, args.upload)
        if os.getenv('PAPEREXEC_UPLOAD_MANIFEST') and inputs != json.loads(os.environ['PAPEREXEC_UPLOAD_MANIFEST']):
            raise ValueError('Scheduled input changed; preview again')
        if inputs and os.getenv('PAPEREXEC_STUDIO_ORIGIN'):
            upload_access(root, inputs, os.environ['PAPEREXEC_STUDIO_ORIGIN'], 'consume')
        self.spec = dict(executor=self.name, image=image_for(root), keep=args.keep_sandbox or bool(os.getenv('PAPEREXEC_STUDIO_ORIGIN')),
                         inputs=inputs,
                         outputs=[transfer_path(root, name, False) for name in args.artifact])
        if getattr(args,'material',None):
            from . import materials
            items = {item['path']:item for item in materials.load(root)['items']}
            self.spec['materials'] = {}
            for name in args.material:
                item = items.get(relative_output(root,name),{})
                if item.get('location') != 'remote' or item.get('status') != 'ready' or materials.check(root,item) != 'ready':
                    raise ValueError('Remote material expired or unavailable; reacquire before running')
                self.spec['materials'][item['path']] = {key:item[key] for key in ('instance_tag','sha256','size')}

    def worker(self, directory, command, timeout):
        write_json(directory / 'remote.json', self.spec)
        return [sys.executable, '-I', '-X', 'utf8', str(Path(__file__).resolve()), str(directory), str(timeout), *command]


def select(root, args):
    selected = os.environ.get('PAPEREXEC_EXECUTOR')
    if selected and args.executor and selected != args.executor:
        raise ValueError('Executor conflicts with the selected workspace environment')
    name = selected or args.executor or 'local'
    if name == 'ssh':
        from .ssh_runner import SSHExecutor
        return SSHExecutor(root,args)
    if name == 'opensandbox':
        return OpenSandboxExecutor(root, args)
    if name != 'local' or args.upload or args.keep_sandbox or getattr(args,'material',None):
        raise ValueError('Invalid executor or remote transfer options for local run')
    return LocalExecutor()


async def remote_digest(box, path, limit=LIMIT):
    script = ('import hashlib,sys; from pathlib import Path; path=Path(sys.argv[1]); '
              f'assert path.resolve()==path and path.is_file() and path.stat().st_size<={int(limit)}; '
              'digest=hashlib.sha256()\nwith path.open("rb") as stream:\n'
              ' for chunk in iter(lambda: stream.read(65536), b""): digest.update(chunk)\n'
              'print(digest.hexdigest())')
    result = await box.commands.run(shlex.join(['python3', '-I', '-c', script, path]))
    digest = ''.join(message.text for message in result.logs.stdout).strip()
    if result.exit_code != 0 or not re.fullmatch('[a-f0-9]{64}', digest):
        raise ValueError('Remote checksum unavailable')
    return digest


async def collect_outputs(box, root, spec, directory=None, partial=False):
    work = spec['workdir']
    collected = spec.setdefault('partial' if partial else 'downloaded', {})
    for name in spec['outputs']:
        if name in spec.get('downloaded', {}) or name in collected:
            continue
        dest = f'outputs/{directory.name}/partial/{name}' if partial else name
        try:
            path = root / transfer_path(root, dest, False)
            expected = await remote_digest(box, work + '/' + name)
            path.parent.mkdir(parents=True, exist_ok=True)
            digest = hashlib.sha256()
            with path.open('xb') as stream:
                try:
                    chunks = await box.files.read_bytes_stream(work + '/' + name)
                    async for chunk in chunks:
                        if stream.tell() + len(chunk) > LIMIT:
                            raise ValueError('Output exceeds 100 MiB')
                        stream.write(chunk)
                        digest.update(chunk)
                    if digest.hexdigest() != expected:
                        raise ValueError('Downloaded file checksum mismatch')
                except BaseException:
                    stream.close()
                    path.unlink(missing_ok=True)
                    raise
            collected[dest] = expected
        except Exception:
            if not partial:
                raise


UPLOAD_WORKER = '''
import hashlib, sys
from pathlib import Path
stage, chunk, dest = map(Path, sys.argv[1:4])
offset, checksum = int(sys.argv[4]), sys.argv[5]
if any(path.resolve() != path for path in (stage, chunk, dest)):
    raise ValueError('Invalid transfer path')
if not checksum:
    if stage.stat().st_size != offset:
        raise ValueError('Invalid transfer size')
    stage.replace(dest)
else:
    data = chunk.read_bytes()
    if hashlib.sha256(data).hexdigest() != checksum:
        raise ValueError('Invalid transfer chunk')
    with stage.open('r+b' if stage.exists() else 'xb') as output:
        if output.seek(0, 2) < offset:
            raise ValueError('Missing transfer chunk')
        output.seek(offset)
        output.write(data)
        output.truncate()
    chunk.unlink()
'''


async def upload_chunks(box, path, dest, digest, size):
    from opensandbox.models.filesystem import WriteEntry
    stage = dest.rsplit('/', 1)[0] + '/.upload-' + os.urandom(16).hex()
    chunk = stage + '.chunk'
    command = ['python3', '-I', '-c', UPLOAD_WORKER, stage, chunk, dest]
    with path.open('rb') as stream:
        while stream.tell() < size:
            offset = stream.tell()
            data = stream.read(min(CHUNK_BYTES, size - offset))
            if not data:
                raise ValueError('Input truncated during transfer')
            append = shlex.join([*command, str(offset), hashlib.sha256(data).hexdigest()])
            for attempt in range(3):
                try:
                    await box.files.write_files([WriteEntry(path=chunk, data=data, mode=600)])
                    result = await box.commands.run(append)
                    if result.exit_code:
                        raise ValueError('Upload chunk rejected')
                    break
                except Exception:
                    if attempt == 2:
                        raise
    if await remote_digest(box, stage, size) != digest:
        raise ValueError('Uploaded material checksum mismatch')
    result = await box.commands.run(shlex.join([*command, str(size), '']))
    if result.exit_code:
        raise ValueError('Could not publish uploaded material')


async def transfer(box, root, spec, command, deadline, stdout, stderr, progress=None, directory=None, timeout=0):
    from opensandbox.models.execd import RunCommandOpts, ExecutionHandlers
    from opensandbox.models.filesystem import WriteEntry
    if progress:
        progress('resources')
    spec['resources'] = await inspect_instance(box)
    spec['observed_at'] = time.time()
    work = spec['workdir'] = workdir(root) if directory else WORK
    if directory:
        archive = work + '/runs/' + directory.name
        result = await box.commands.run(shlex.join(['mkdir', '-p', '--', work, archive, work+'/checkpoints']))
        if result.exit_code != 0:
            raise ValueError('Unable to initialize task directory')
    if progress:
        progress('upload')
    for name, item in spec.get('materials',{}).items():
        if (item['instance_tag'] != instance_tag(box.id) or
                await remote_digest(box, work+'/'+relative_output(root,name), item['size']) != item['sha256']):
            raise ValueError('Remote material changed or expired; reacquire before running')
    if spec['outputs']:
        paths = [work + '/' + name for name in spec['outputs']]
        result = await box.commands.run(' && '.join('test ! -e ' + shlex.quote(path) for path in paths))
        if result.exit_code != 0:
            raise ValueError('Output already exists in retained instance')
    for name, digest in spec['inputs'].items():
        path = root / transfer_path(root, name, True)
        size = path.stat().st_size
        if fingerprint(path) != digest or size > LIMIT and registered_digest(root, name, size) != digest:
            raise ValueError('Input changed after launch')
        dest = work + '/' + name
        if spec.get('synced', {}).get(name) == digest:
            try:
                if await remote_digest(box, dest, max(size, LIMIT)) == digest:
                    spec.setdefault('reused', []).append(name)
                    continue
            except ValueError:
                pass
        if '/' in name:
            result = await box.commands.run('mkdir -p -- ' + shlex.quote(dest.rsplit('/', 1)[0]))
            if result.exit_code != 0:
                raise ValueError('Unable to prepare input directory')
        start = time.monotonic()
        if size > CHUNK_BYTES:
            if size + CHUNK_BYTES > (spec['resources'].get('disk_free') or 0) * .8:
                raise ValueError('Insufficient remote space for upload')
            await upload_chunks(box, path, dest, digest, size)
            spec['resources']['disk_free'] -= size
        else:
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() != digest:
                raise ValueError('Input changed before upload')
            await box.files.write_files([WriteEntry(path=dest, data=data, mode=600)])
            if await remote_digest(box, dest) != digest:
                raise ValueError('Uploaded file checksum mismatch')
        if size >= 65536:
            spec['upload_rate'] = size/max(.001, time.monotonic()-start)

    async def output(message):
        stdout.write(message.text.encode('utf-8'))
        stdout.flush()

    async def error(message):
        stderr.write(message.text.encode('utf-8'))
        stderr.flush()

    handlers = ExecutionHandlers(on_stdout=output, on_stderr=error, skip_accumulation=True)
    if progress:
        progress('execute')
    with compute.measure(directory, timeout) as cap:
        seconds = min(cap or 1800, deadline - time.time())
        if seconds <= 0:
            raise asyncio.TimeoutError
        phase_budget = read_json(directory / 'execution-info.json', {}).get('phase_seconds') if directory else None
        opts = RunCommandOpts(working_directory=work, timeout=timedelta(seconds=seconds),
                              envs={'OMP_NUM_THREADS': '2', 'OPENBLAS_NUM_THREADS': '2', 'MKL_NUM_THREADS': '2',
                                    'REPRO_RUN_DIR': archive if directory else work, **compute.timing(seconds),
                                    **({'REPRO_PHASE_SECONDS': json.dumps(phase_budget)} if phase_budget else {})})
        spec['started'] = True
        if spec.get('environment_setup'):
            script = Path(__file__).with_name('env_worker.py').read_text(encoding='utf-8')
            command = ['python3', '-I', '-c', script, *command[3:]]
        if spec.get('blocks'):
            from paperexec_plugin.blocks import remote_command
            command = remote_command(spec['blocks'],spec['outputs'][0],command,seconds)
        try:
            result = await asyncio.wait_for(box.commands.run(shlex.join(command), opts=opts, handlers=handlers), seconds)
        except asyncio.TimeoutError:
            if directory:
                write_json(directory / 'termination.json', {'timed_out': True})
            return 124
    if result.exit_code != 0 or result.error:
        if directory and spec.get('keep') and result.exit_code in range(1, 124):
            if spec['outputs']:
                await asyncio.wait_for(collect_outputs(box, root, spec, directory, True), 12)
            health = await asyncio.wait_for(box.commands.run('true'), 5)
            spec['clean_exit'] = health.exit_code == 0 and not getattr(health, 'error', None)
        return result.exit_code or 125
    if progress:
        progress('download')
    await collect_outputs(box, root, spec, directory)
    if directory and spec.get('keep'):
        for name in spec['outputs']:
            dest = archive + '/' + name
            result = await box.commands.run(shlex.join(['mkdir','-p','--',dest.rsplit('/',1)[0]]) + ' && ' +
                                            shlex.join(['cp','--',work+'/'+name,dest]))
            if result.exit_code != 0:
                spec['archive_incomplete'] = True
    return 0


async def execute(directory, command, timeout, stdout, stderr):
    root = directory.parents[2]
    path = lease_path(root)
    spec = read_json(directory / 'remote.json')
    overhead = 300 if os.getenv('PAPEREXEC_METER') else 0
    deadline = min(time.time() + (timeout or 1800) + overhead, float(os.environ.get('REPRO_BUDGET_DEADLINE', 'inf')))
    ttl = max(60, int(deadline - time.time()) + 60)
    box = None
    with lock(path.with_suffix('.lock'), timeout=1):
        if time.time() >= deadline:
            write_json(directory / 'termination.json', {'timed_out': True})
            return 124
        try:
            expected = spec.get('environment_instance')
            if expected and instance_tag(idle_lease(root).get('id', '')) != expected:
                stderr.write(b'Task environment expired; restore the snapshot before retrying.\n')
                return 125
            box, lease = await asyncio.wait_for(checkout(path, ttl, directory.name, expected=expected, image=spec.get('image')), max(.01, deadline-time.time()))
            spec.update(instance=box.id, image=lease['image'], expires=lease['expires'], state='running', synced=lease.get('synced', {}))
            write_json(directory / 'remote.json', spec)
            task = asyncio.create_task(transfer(box, root, spec, command, deadline, stdout, stderr, directory=directory, timeout=timeout))
            while True:
                cancel = (directory / 'cancel.request').exists()
                if cancel or time.time() >= deadline:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                    write_json(directory / 'termination.json', {'timed_out': not cancel})
                    return 143 if cancel else 124
                if task.done():
                    break
                await asyncio.wait([task], timeout=.15)
            code = task.result()
            if spec['keep'] and (code == 0 or spec.get('clean_exit')) and not (directory / 'cancel.request').exists():
                lease.update(resources=spec['resources'], observed_at=spec['observed_at'],
                             synced={**spec['synced'], **spec['inputs']}, upload_rate=spec.get('upload_rate',lease.get('upload_rate')))
                await park(box, path, lease)
                spec.update(state='idle', expires=lease['expires'])
            return code
        finally:
            if box:
                try:
                    if spec.get('state') != 'idle':
                        if spec.get('started') and len(spec.get('downloaded',{})) < len(spec['outputs']):
                            try:
                                await asyncio.wait_for(collect_outputs(box, root, spec, directory, True), 12)
                            except asyncio.TimeoutError:
                                spec['partial_timeout'] = True
                        spec['state'] = 'unknown'
                        await asyncio.wait_for(box.kill(), 10)
                        path.unlink(missing_ok=True)
                        spec['state'] = 'released'
                finally:
                    write_json(directory / 'remote.json', spec)
                    await box.close()


def run_remote(directory, command, timeout, stdout, stderr):
    if read_json(directory/'remote.json',{}).get('executor')=='ssh':
        from paperexec_plugin import ssh_runner
        return ssh_runner.run(directory,command,timeout,stdout,stderr)
    try:
        return asyncio.run(execute(directory, command, timeout, stdout, stderr))
    except asyncio.TimeoutError:
        if read_json(directory / 'remote.json', {}).get('state') == 'unknown':
            stderr.write(b'OpenSandbox release not confirmed; inspect lease or wait for TTL.\n')
            return 125
        write_json(directory / 'termination.json', {'timed_out': True})
        return 124
    except Exception as exc:
        stderr.write(f'OpenSandbox: {type(exc).__name__}; check connection, lease and transfer manifest. No local fallback.\n'.encode())
        return 125


if __name__ == '__main__':
    directory = Path(sys.argv[1])
    result = run_remote(directory, sys.argv[3:], int(sys.argv[2]), sys.stdout.buffer, sys.stderr.buffer)
    temporary = directory / 'exitcode.tmp'
    temporary.write_text(str(result))
    temporary.replace(directory / 'exitcode')
