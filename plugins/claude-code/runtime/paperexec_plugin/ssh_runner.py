import base64
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import json
import os
from pathlib import Path
import subprocess
import threading
import time
import uuid

from . import compute, executor, ssh_profiles
from .storage import lock, read_json, write_json


_session = ContextVar('ssh_session',default=None)


@contextmanager
def session(spec):
    record = ssh_profiles.load()
    value = record['profile']
    if spec['target']!=ssh_profiles.identifier(value):
        raise ValueError('SSH destination changed')
    if value.get('auth')=='password' or record['resources'].get('agent_stream')!=1:
        yield
        return
    python = 'python3' if record['resources'].get('system_controller') else value['python']
    command = ssh_profiles.command(python,ssh_profiles.agent_script(value))
    with subprocess.Popen(ssh_profiles.client(value,command),stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as process:
        token = _session.set((spec['target'],process))
        spec['transport'] = 'ssh-stream'
        try:
            yield
        finally:
            _session.reset(token)
            try:
                process.stdin.close()
                process.wait(timeout=3)
            except (OSError,subprocess.TimeoutExpired):
                process.kill()


def frame(process,payload,timeout):
    if len(payload)>8*1024**2:
        raise ValueError('SSH request exceeds frame limit')
    timer = threading.Timer(timeout,process.kill)
    timer.start()
    try:
        process.stdin.write(f'FRAME {len(payload)}\n'.encode()+payload)
        process.stdin.flush()
        line = process.stdout.readline(8*1024**2)
        if not line.endswith(b'\n'):
            raise ConnectionError('Truncated SSH frame')
        response = json.loads(line)
    except (OSError,ValueError) as exc:
        _session.set(None)
        process.kill()
        raise ConnectionError('SSH_DISCONNECTED: interrupted SSH session') from exc
    finally:
        timer.cancel()
    if not isinstance(response,dict) or 'result' not in response:
        raise ValueError('SSH remote operation rejected: check paths, inputs and output names')
    return response['result']


class SSHExecutor(executor.OpenSandboxExecutor):
    name = 'ssh'

    def __init__(self,root,args):
        from paperexec.cli import _redact_command
        if args.material or args.keep_sandbox or _redact_command(args.command)!=args.command:
            raise ValueError('Use reviewed --upload files, not sandbox materials, credentials or lease options')
        profile = ssh_profiles.load()['profile']
        target = ssh_profiles.identifier(profile)
        inputs = executor.upload_manifest(root,args.upload)
        executor.validate_ssh_script(args.command, inputs)
        if inputs and os.getenv('PAPEREXEC_STUDIO_ORIGIN'):
            executor.upload_access(root,inputs,os.environ['PAPEREXEC_STUDIO_ORIGIN'],'consume',target)
        self.spec = dict(executor='ssh',target=target,task=executor.lease_path(root).stem[:24],inputs=inputs,
                         outputs=[executor.transfer_path(root,name,False) for name in args.artifact])


def exchange(spec,action,body=b'',**fields):
    record = ssh_profiles.load()
    value = record['profile']
    if spec['target']!=ssh_profiles.identifier(value):
        raise ValueError('SSH destination changed')
    if record['resources'].get('system_controller'):
        value = dict(value,python='python3')
    request = dict(task=spec['task'],token=spec['token'],action=action,workspace_name=spec['workspace_name'],
                   folder=spec.get('folder'),workdir=spec.get('workdir'),**fields)
    payload = json.dumps(request).encode()+b'\n'+body
    timeout = 15 if action=='status' else 120
    if value.get('auth')=='password':
        return json.loads(ssh_profiles.bridge(spec['target'],'agent',payload,timeout))
    active = _session.get()
    if active and active[0]==spec['target']:
        return frame(active[1],payload,timeout)
    source = ssh_profiles.agent_script(value)
    return json.loads(ssh_profiles.call(value, source, payload,timeout=timeout))


def upload(root,spec):
    bundle = []
    payload = bytearray()
    def flush():
        if bundle:
            exchange(spec,'upload',bytes(payload),bundle=bundle)
            payload.clear()
            bundle.clear()
    for name,checksum in spec['inputs'].items():
        path = root / executor.transfer_path(root,name,True)
        if executor.fingerprint(path)!=checksum:
            raise ValueError('SSH upload changed after review')
        if name in spec.get('reused',[]):
            continue
        size = path.stat().st_size
        with path.open('rb') as stream:
            if size<=256*1024:
                if len(payload)+size>executor.CHUNK_BYTES:
                    flush()
                chunk = stream.read(size+1)
                if len(chunk)!=size or hashlib.sha256(chunk).hexdigest()!=checksum:
                    raise ValueError('SSH upload changed after review')
                bundle.append((name,checksum,size))
                payload.extend(chunk)
                continue
            while True:
                offset = stream.tell()
                chunk = stream.read(executor.CHUNK_BYTES)
                last = stream.tell()>=size
                if not chunk and not last:
                    raise ValueError('SSH input changed')
                exchange(spec,'upload',chunk,path=name,digest=checksum,offset=offset,last=last)
                if last:
                    break
    flush()


def download(root,spec,directory):
    for name in spec['outputs']:
        if name in spec.get('downloaded',{}):
            continue
        path = root / executor.transfer_path(root,name,False)
        path.parent.mkdir(parents=True,exist_ok=True)
        temporary = directory/('transfer-'+uuid.uuid4().hex)
        try:
            checksum = hashlib.sha256()
            with temporary.open('xb') as stream:
                while True:
                    response = exchange(spec,'download',path=name,limit=executor.LIMIT,offset=stream.tell())
                    chunk = base64.b64decode(response['data'],validate=True)
                    if stream.tell()+len(chunk)>executor.LIMIT or not chunk and not response.get('digest'):
                        raise ValueError('SSH output outside transfer limits')
                    stream.write(chunk)
                    checksum.update(chunk)
                    if response.get('digest'):
                        break
            if checksum.hexdigest()!=response['digest']:
                raise ValueError('SSH output digest mismatch')
            executor.transfer_path(root,name,False)
            os.link(temporary,path)
            spec.setdefault('downloaded',{})[name] = checksum.hexdigest()
            write_json(directory/'remote.json',spec)
        finally:
            temporary.unlink(missing_ok=True)


def follow(directory,spec,stdout,stderr):
    retry = 1
    while True:
        try:
            state = exchange(spec,'status',stdout=stdout.tell(),stderr=stderr.tell(),cancel=(directory/'cancel.request').exists())
        except ConnectionError:
            spec['state'] = 'reconnecting'
            write_json(directory/'remote.json',spec)
            if time.time()>spec['deadline']+120:
                raise
            time.sleep(retry)
            retry = min(10,retry*2)
            continue
        retry = 1
        if spec['state']!='running':
            spec['state'] = 'running'
            write_json(directory/'remote.json',spec)
        for channel,stream in [('stdout',stdout),('stderr',stderr)]:
            stream.write(base64.b64decode(state.get(channel,''),validate=True))
            stream.flush()
        if state.get('more'):
            continue
        if 'code' in state:
            if state['cancelled'] or state['timed_out']:
                write_json(directory/'termination.json',{'timed_out':state['timed_out']})
            return state
        if time.time()>spec['deadline']+120:
            raise ConnectionError('SSH_DISCONNECTED: unconfirmed exit')
        time.sleep(1)


def run(directory,command,timeout,stdout,stderr):
    root = directory.parents[2]
    path = directory/'remote.json'
    spec = read_json(path)
    spec.update(token=uuid.uuid4().hex,state='uploading',workspace_name=root.name)
    write_json(path,spec)
    try:
        with lock(ssh_profiles.HOME/'locks'/(spec['task']+'.lock'),timeout=1),session(spec):
            prepared = exchange(spec,'prepare',inputs=spec['inputs'])
            spec.update(workdir=prepared['workdir'],folder=prepared['folder'],reused=prepared.get('reused',[]))
            write_json(path,spec)
            upload(root,spec)
            value = ssh_profiles.load()['profile']
            if command[0] in ('python','python3','python.exe','python3.exe'):
                command = [value['python'],*command[1:]]
            if spec.get('environment_setup'):
                worker = '\n'.join(Path(__file__).with_name(name).read_text(encoding='utf-8')
                                   for name in ('ssh_science.py','env_worker.py'))
                command = [value['python'],'-I','-c',worker,*command[3:]]
            deadline = float(os.environ.get('REPRO_BUDGET_DEADLINE','inf'))
            limit = min(timeout or 1800,deadline-time.time())
            if limit<1 or (directory/'cancel.request').exists():
                write_json(directory/'termination.json',dict(timed_out=limit<1))
                return 124 if limit<1 else 143
            with compute.measure(directory,limit) as cap:
                spec.update(state='launching',deadline=time.time()+cap)
                write_json(path,spec)
                launch = dict(command=command,timeout=cap,timing=compute.timing(cap))
                if spec.get('base_guard'):
                    launch['base_guard'] = spec['base_guard']
                monitor = Path(__file__).with_name('ssh_monitor.py').read_bytes()
                try:
                    verified_inputs = {**spec.get('staged_inputs',{}), **spec['inputs']}
                    exchange(spec,'start',monitor,launch=launch,inputs=verified_inputs,outputs=spec['outputs'])
                except ConnectionError:
                    spec['state'] = 'reconnecting'
                state = follow(directory,spec,stdout,stderr)
            spec.update(state='exited',elapsed=state['elapsed'],returncode=state['code'])
            write_json(path,spec)
            if not state['code']:
                download(root,spec,directory)
            spec['state'] = 'finished'
            write_json(path,spec)
            return state['code']
    except (OSError, ValueError, TimeoutError) as exc:
        spec['state'] = 'unknown' if spec['state'] in ('launching','running','reconnecting') else 'failed'
        write_json(path,spec)
        stderr.write(('SSH: '+str(exc)+'; no local fallback.\n').encode())
        return 125
