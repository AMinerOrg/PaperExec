import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys


def digest(path):
    value = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda:stream.read(1048576), b''):
            value.update(chunk)
    return value.hexdigest()


def checked(root, name):
    path = root / name
    if path.resolve()!=path or not path.is_relative_to(root) or not name or path==root:
        raise ValueError('Invalid task path')
    return path


def dispatch(request, body):
    task, token = request['task'],request['token']
    if not re.fullmatch('[a-f0-9]{24}',task) or not re.fullmatch('[a-f0-9]{32}',token):
        raise ValueError('Invalid task identity')
    root = task_path(WORK_ROOT,request)
    for name in [request.get('path',''), *request.get('inputs',{}), *request.get('outputs',[])]:
        if name and (Path(name).is_absolute() or Path(name).parts[0] in (
                '.paperexec-task','.paper-repro-task','.jobs','.paperexec-cache','.paper-repro-cache')):
            raise ValueError('Reserved task path')
    if request['action']=='prepare':
        reused = []
        for name,expected in request.get('inputs',{}).items():
            path = checked(root,name)
            if path.is_file() and digest(path)==expected:
                reused.append(name)
        return dict(workdir=str(root),folder=root.name,reused=reused)
    job = checked(root, '.jobs/'+token)
    job.mkdir(parents=True,exist_ok=True,mode=0o700)
    action = request['action']
    if action=='upload' and 'bundle' in request:
        offset = 0
        staged = []
        for index,(name,expected,size) in enumerate(request['bundle']):
            if not name or Path(name).parts[0].startswith('.') or size<0 or offset+size>len(body):
                raise ValueError('Invalid file bundle')
            path = checked(root,name)
            chunk = body[offset:offset+size]
            offset += size
            if hashlib.sha256(chunk).hexdigest()!=expected:
                raise ValueError('Upload mismatch')
            temporary = checked(job,'bundle-'+str(index))
            with temporary.open('xb') as output:
                output.write(chunk)
            staged.append((temporary,path))
        if offset!=len(body):
            raise ValueError('Unexpected upload bytes')
        for temporary,path in staged:
            path.parent.mkdir(parents=True,exist_ok=True)
            temporary.replace(path)
        return {}
    if action == 'upload':
        path = checked(root,request['path'])
        path.parent.mkdir(parents=True,exist_ok=True)
        temporary = checked(job,request['digest']+'.part')
        with temporary.open('xb' if not request['offset'] else 'ab') as stream:
            if stream.tell()!=request['offset']:
                raise ValueError('Invalid offset')
            stream.write(body)
        if request['last']:
            if digest(temporary)!=request['digest']:
                raise ValueError('Upload mismatch')
            temporary.replace(path)
        return {}
    if action == 'start':
        for name,expected in request['inputs'].items():
            if digest(checked(root,name))!=expected:
                raise ValueError('Input changed')
        for name in request['outputs']:
            path = checked(root,name)
            if path.exists():
                raise ValueError('Choose a new output')
            path.parent.mkdir(parents=True,exist_ok=True)
        if request['launch']['command'][0]=='python3':
            request['launch']['command'][0] = sys.executable
        with checked(job,'launch.json').open('x',encoding='utf-8') as launch:
            json.dump(request['launch'],launch)
        subprocess.Popen([sys.executable,'-I','-c',body.decode(),str(job)],cwd=root,start_new_session=True,
                         stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        return {}
    if action == 'status':
        if request.get('cancel'):
            checked(job,'cancel').touch()
        result = checked(job,'result.json')
        response = json.loads(result.read_bytes()) if result.is_file() else {}
        for channel in ('stdout','stderr'):
            path = checked(job,channel)
            if path.is_file():
                with path.open('rb') as stream:
                    stream.seek(request[channel])
                    response[channel] = base64.b64encode(stream.read(65536)).decode()
                    if stream.read(1):
                        response['more'] = True
        return response
    if action == 'download':
        path = checked(root,request['path'])
        if not path.is_file() or path.stat().st_size>request['limit']:
            raise ValueError('Invalid output')
        with path.open('rb') as stream:
            stream.seek(request['offset'])
            chunk = stream.read(1048576)
            return dict(data=base64.b64encode(chunk).decode(),digest=None if stream.read(1) else digest(path))
    raise ValueError('Invalid action')


if __name__ == '__main__':
    os.umask(0o077)
    stream = sys.stdin.buffer
    for header in iter(stream.readline,b''):
        if not header.startswith(b'FRAME '):
            print(json.dumps(dispatch(json.loads(header),stream.read())))
            break
        size = int(header[6:])
        if not 0 < size <= 8*1024**2:
            raise ValueError('Invalid frame length')
        payload = stream.read(size)
        if len(payload)!=size:
            break
        request,separator,body = payload.partition(b'\n')
        if not separator:
            break
        try:
            response = dict(result=dispatch(json.loads(request),body))
        except (ValueError,OSError,KeyError,TypeError):
            response = dict(error=True)
        print(json.dumps(response),flush=True)
