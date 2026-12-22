import asyncio
import json
import math
import os
from pathlib import Path
import re
import shlex
import shutil
import textwrap
import time

from . import downloads, executor, sources
from .storage import lock, relative_output


def choose(local, remote, free, upload=None, upload_limit=executor.LIMIT):
    if not local and not remote:
        raise ValueError('本机与沙盒均未取得有效样本，请检查来源或指定下载位置')
    if local and remote and (local['size'] != remote['size'] or local['prefix'] != remote['prefix']):
        raise ValueError('两端返回的材料不同，请核对版本或校验值后指定来源')
    size = (local or remote)['size']
    total = size or executor.LIMIT
    if total > free * .8:
        raise ValueError('远程磁盘不足，优先选择独立分片')
    if not (local or remote)['rate']:
        if not remote and total > upload_limit:
            raise ValueError('远程不可达，材料超过上传限制，请选择独立分片')
        return dict(location='remote' if remote else 'local',size=size,remote_free=free)
    local_eta = remote_eta = math.inf
    if local and size and size <= upload_limit:
        local_eta = local['latency'] + size/local['rate'] + size/(upload or 2*1024**2)
    if remote:
        remote_eta = remote['latency'] + total/remote['rate']
    if min(local_eta,remote_eta) == math.inf:
        raise ValueError('远程不可达，且本机文件大小未知或超过上传限制，请选择独立分片')
    location = 'local' if local_eta < .85*remote_eta else 'remote'
    return dict(location=location, size=size, local_seconds=round(local_eta,2) if local_eta != math.inf else None,
                remote_seconds=round(remote_eta,2) if remote_eta != math.inf else None,
                upload_basis='measured' if upload else 'estimate', remote_free=free)


REMOTE = '''
import sys, shutil, tempfile
from pathlib import Path
params = json.loads(sys.argv[1])
url = params['url']
os.environ['PAPEREXEC_DEADLINE'] = str(time.time()+params['timeout'])
if params['op'] == 'sample':
    print(json.dumps(sample_source(url,params['maximum'],params['limit'])))
elif params['op'] == 'inspect':
    print(json.dumps(inspect_source(params['action'],url,params['ref'],params['prefix'],params['offset'])))
elif params['op'] == 'restore':
    target = Path(params['target'])
    source = Path('/repro-objects')/params['expected']
    if not source.exists():
        print(json.dumps(dict(miss=True)))
    elif source.stat().st_size > params['limit'] or source.stat().st_size > shutil.disk_usage('/workspace').free*.8:
        print(json.dumps(dict(required=source.stat().st_size,free=shutil.disk_usage('/workspace').free)))
    else:
        if source.resolve() != source or not source.is_file() or target.resolve() != target:
            raise ValueError('Invalid object path')
        target.parent.mkdir(parents=True,exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent) as folder:
            tmp = Path(folder)/'cache'
            digest = hashlib.sha256()
            with source.open('rb') as stream, tmp.open('xb') as output:
                for chunk in iter(lambda:stream.read(65536),b''):
                    if output.tell()+len(chunk) > params['limit']:
                        raise ValueError('Oversized cached object')
                    digest.update(chunk)
                    output.write(chunk)
            if digest.hexdigest() != params['expected']:
                raise ValueError('Corrupt cached object')
            os.link(tmp,target)
            print(json.dumps(dict(resolved_url=url,sha256=digest.hexdigest(),size=target.stat().st_size,cache_hit=True)))
else:
    target = Path(params['target'])
    if target.resolve() != target or target.exists():
        raise ValueError('Invalid destination')
    target.parent.mkdir(parents=True,exist_ok=True)
    free = int(shutil.disk_usage(target.parent).free*.8)
    with tempfile.TemporaryDirectory(dir=target.parent) as folder:
        tmp = Path(folder)/'part'
        try:
            resolved, checksum = download(url,tmp,min(free,params['limit']),params['unknown'],params.get('pdf', False))
        except DownloadLimit as error:
            print(json.dumps(dict(required=error.size,free=free)))
        else:
            if params['expected'] and checksum != params['expected']:
                raise ValueError('Checksum mismatch')
            os.link(tmp,target)
            print(json.dumps(dict(resolved_url=resolved,sha256=checksum,size=target.stat().st_size)))
'''


async def invoke(box, params):
    from opensandbox.models.execd import RunCommandOpts
    from datetime import timedelta
    script = Path(sources.__file__).read_text(encoding='utf8') + '\ntry:\n' + textwrap.indent(REMOTE, '    ')
    script += '\nexcept (OSError, ValueError) as error:\n    print(json.dumps(dict(failure=diagnosis(error))))'
    command = shlex.join(['python3','-I','-c',script,json.dumps(params)])
    timeout = params['timeout']
    result = await asyncio.wait_for(box.commands.run(command, opts=RunCommandOpts(timeout=timedelta(seconds=timeout))), timeout+2)
    if result.exit_code != 0 or result.error:
        raise ValueError('沙盒下载失败，请检查公网访问、材料版本与校验值')
    data = json.loads(''.join(line.text for line in result.logs.stdout))
    if data.get('failure'):
        raise ValueError('Remote source: ' + sources.diagnosis(ValueError(str(data['failure']))))
    return data


async def probe(operation):
    try:
        return await asyncio.wait_for(operation, 9)
    except Exception as error:
        return {'status': sources.diagnosis(error)}


async def session(root, operation):
    path = executor.lease_path(root)
    with lock(path.with_suffix('.lock'), timeout=1):
        box, lease = await asyncio.wait_for(executor.checkout(path, 540, 'materials', image=executor.image_for(root)), 45)
        try:
            facts = await asyncio.wait_for(executor.inspect_instance(box), 20)
            lease.update(resources=facts, observed_at=time.time())
            try:
                result = await operation(box, lease)
            except ValueError:
                await executor.park(box,path,lease)
                raise
            await executor.park(box,path,lease)
            return result
        finally:
            try:
                if lease.get('state') != 'idle':
                    await asyncio.wait_for(box.kill(),10)
                    path.unlink(missing_ok=True)
            finally:
                await box.close()


def perform(root, operation):
    try:
        return asyncio.run(session(root, operation))
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f'沙盒材料操作未完成（{type(exc).__name__}），请核对实例与连接') from None


def inspect_source(root, args):
    if args.action == 'tree':
        if args.value.startswith('https://gitlab.'):
            sources.gitlab_project(args.value, args.ref)
        else:
            sources.repository_ref(args.value, args.ref)
    else:
        args.value = sources.file_url(args.value)
    params = dict(op='inspect', action=args.action, url=args.value, ref=args.ref, prefix=args.prefix,
                  offset=args.offset, timeout=sources.time_left(20 if args.action == 'tree' else 7))
    if args.action == 'tree' and args.location != 'remote':
        try:
            return dict(sources.inspect_source(args.action, args.value, args.ref, args.prefix, args.offset), location='local')
        except (ValueError, OSError):
            pass
    async def inspect(box, lease):
        if args.action == 'tree' or args.location == 'remote':
            return dict(await invoke(box, params), location='remote')
        local, remote = await asyncio.gather(probe(asyncio.to_thread(sources.inspect_source, 'probe', args.value)),
                                             probe(invoke(box, params)))
        return dict(local=local, remote=remote)
    return perform(root, inspect)


def relay(root, url, target, limit, unknown, pdf):
    import hashlib
    import uuid
    sources.public_url(url)
    maximum = min(limit, executor.LIMIT)
    async def retrieve(box, lease):
        remote = executor.workdir(root) + '/incoming/' + uuid.uuid4().hex
        result = await invoke(box, dict(op='download', url=url, target=remote, limit=maximum,
                                       expected=None, unknown=unknown, pdf=pdf, timeout=sources.time_left(120)))
        if 'required' in result:
            raise ValueError('Remote relay exceeds available space or transfer limit; choose a smaller independent file')
        sources.public_url(result['resolved_url'])
        digest = hashlib.sha256()
        with target.open('xb') as output:
            async for chunk in await box.files.read_bytes_stream(remote):
                if output.tell() + len(chunk) > maximum:
                    raise ValueError('Remote relay exceeded transfer limit')
                digest.update(chunk)
                output.write(chunk)
        if not target.stat().st_size or target.stat().st_size != result['size'] or digest.hexdigest() != result['sha256']:
            raise ValueError('Incomplete relay or checksum mismatch')
        return result['resolved_url'], digest.hexdigest()
    async def bounded(box, lease):
        return await asyncio.wait_for(retrieve(box, lease), sources.time_left(150))
    return perform(root, bounded)


def route(root, url, limit, mode):
    sources.public_url(url)
    async def compare(box, lease):
        free = lease['resources'].get('disk_free') or 0
        if mode == 'remote' or limit < 2:
            return dict(location='remote',remote_free=free)
        maximum = min(limit//2,262144)
        local, remote = await asyncio.gather(probe(asyncio.to_thread(sources.sample_source,url,maximum,limit)),
            probe(invoke(box,dict(op='sample',url=url,timeout=sources.time_left(7),maximum=maximum,limit=limit))))
        statuses = dict(local=local.get('status','sampled'),remote=remote.get('status','sampled'))
        local = local if 'size' in local else None
        remote = remote if 'size' in remote else None
        if not local and not remote:
            raise ValueError(f"Source unavailable: local={statuses['local']}; remote={statuses['remote']}")
        if local and local.get('size',0) and local['size'] > shutil.disk_usage(root).free*.8:
            local = None
        result = choose(local, remote, free, lease.get('upload_rate'), executor.MATERIAL_LIMIT)
        if (downloads.dynamic() and 0 < (result['size'] or 0) <= 16 * 1024**2
                and result['size'] < shutil.disk_usage(root).free * .8):
            result.update(relay=result['location'] == 'remote', location='local')
        return dict(result, probes=statuses)
    return perform(root, compare)


async def cached_download(box, params):
    checksum = params['expected']
    if not re.fullmatch('[0-9a-f]{64}',checksum):
        raise ValueError('Cache requires a pinned SHA-256')
    restore = dict(params,op='restore')
    result = await invoke(box,restore)
    if not result.get('miss'):
        return result
    writer = await executor.create(260,writer=True)
    try:
        result = await invoke(writer,dict(params,target='/repro-objects/'+checksum,timeout=sources.time_left(200)))
        if 'required' in result:
            return result
    finally:
        try:
            await asyncio.wait_for(writer.kill(),10)
        finally:
            await writer.close()
    restored = await invoke(box,dict(restore,timeout=sources.time_left(60)))
    if restored.get('miss'):
        raise ValueError('Persistent volume not visible in the task sandbox')
    return dict(restored,cache_hit=False)


def fetch(root, item, limit, unknown):
    url = item['source']
    sources.public_url(url)
    path = relative_output(root,item['path'])
    expected = item.get('expected_sha256')
    async def transfer(box, lease):
        params = dict(op='download',url=url,target=executor.workdir(root)+'/'+path,
                      limit=limit,expected=expected,unknown=unknown,timeout=sources.time_left(200))
        if expected and os.getenv('PAPEREXEC_CACHE_VOLUME'):
            result = await cached_download(box,params)
        else:
            result = await invoke(box,params)
        if 'required' in result:
            if result['required'] > result['free'] or result['required'] <= limit:
                raise ValueError('远程磁盘不足，请选择分片')
            return result
        if (not 0 < result['size'] <= limit or not re.fullmatch('[0-9a-f]{64}',result['sha256'])
                or expected and result['sha256'] != expected):
            raise ValueError('远程材料校验失败')
        sources.public_url(result['resolved_url'])
        return dict(result, instance_tag=executor.instance_tag(box.id), directory=False)
    return perform(root, transfer)


def available(root, item):
    lease = executor.idle_lease(root)
    return bool(lease and item.get('instance_tag') == executor.instance_tag(lease['id']))
