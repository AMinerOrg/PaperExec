"""Operator-only OpenSandbox snapshot lifecycle, independent of task leases."""
import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta
import json
import os
import shlex
import time
import uuid

from . import executor
from .storage import lock, read_json, write_json


BASE_IMAGE = 'sandbox-runtime:latest'


@asynccontextmanager
async def manager_session():
    from opensandbox import SandboxManager
    manager = await SandboxManager.create(executor.connection())
    try:
        yield manager
    finally:
        await manager.close()


@asynccontextmanager
async def disposable(snapshot=None, seconds=240, *, transfer_timeout=None):
    from opensandbox import Sandbox
    source = dict(snapshot_id=snapshot) if snapshot else dict(image=BASE_IMAGE)
    connection = executor.connection()
    if transfer_timeout:
        connection.request_timeout = timedelta(seconds=transfer_timeout)
    box = await Sandbox.create(**source, connection_config=connection, entrypoint=['sleep','infinity'],
                               resource={'cpu':'2','memory':'4Gi'}, timeout=timedelta(seconds=seconds))
    try:
        yield box
    finally:
        try:
            await box.kill()
        finally:
            await box.close()


async def checked(box, command, seconds=25):
    from opensandbox.models.execd import RunCommandOpts
    result = await asyncio.wait_for(box.commands.run(shlex.join(command),
        opts=RunCommandOpts(timeout=timedelta(seconds=seconds))), seconds+10)
    if result.exit_code != 0 or result.error:
        raise ValueError('Template command failed (exit '+str(result.exit_code)+')')
    return ''.join(message.text for message in result.logs.stdout).strip()


async def wait_ready(manager, ident, seconds=120):
    deadline = time.monotonic()+seconds
    while True:
        info = await manager.get_snapshot(ident)
        state = info.status.state.lower()
        if state == 'ready':
            return info
        if state in ('failed','error','deleting','deleted'):
            raise ValueError('Snapshot is not restorable: '+state)
        if time.monotonic() >= deadline:
            raise TimeoutError('Snapshot not ready within the deadline')
        await asyncio.sleep(2)


async def delete_owned(manager, record):
    deadline = time.monotonic()+60
    requested = False
    while True:
        try:
            info = await manager.get_snapshot(record['id'])
        except Exception as exc:
            if getattr(exc, 'status_code', None) == 404:
                return
            raise
        if info.name != record['name'] or info.sandbox_id != record['source']:
            raise ValueError('Snapshot ownership mismatch')
        if not requested and info.status.state.lower() not in ('deleting','creating','pending'):
            await manager.delete_snapshot(record['id'])
            requested = True
        if time.monotonic() >= deadline:
            raise TimeoutError('Snapshot deletion not confirmed')
        await asyncio.sleep(2)


def directory():
    return executor.HOME / 'environments'


async def recover_pending(manager):
    path = directory() / 'pending.json'
    record = read_json(path, {})
    if not record:
        return
    if record['domain'] != executor.DOMAIN:
        raise ValueError('Pending snapshot belongs to another service')
    from .environment_templates import registry
    if record.get('id') in registry()['templates']:
        path.unlink()
        return
    if not record.get('id'):
        from opensandbox.models.sandboxes import SnapshotFilter
        page = await manager.list_snapshots(SnapshotFilter(name=record['name'], sandbox_id=record['source'], page_size=2))
        matches = [item for item in page.snapshot_infos if item.name == record['name'] and item.sandbox_id == record['source']]
        if len(matches) != 1:
            raise ValueError('Unconfirmed snapshot creation; check pending.json with the operator')
        record['id'] = matches[0].id
    await delete_owned(manager, record)
    path.unlink()


async def capture(manager, box, label):
    path = directory() / 'pending.json'
    if path.exists():
        raise ValueError('Resolve the pending snapshot first')
    record = dict(domain=executor.DOMAIN, name='paperexec-'+label+'-'+uuid.uuid4().hex[:12], source=box.id)
    write_json(path, record)
    try:
        info = await box.create_snapshot(name=record['name'])
    except Exception as exc:
        if getattr(exc,'status_code',None) in (400,401,403,404,405,422):
            path.unlink()
        raise
    record['id'] = info.id
    write_json(path, record)
    info = await wait_ready(manager, info.id)
    if info.sandbox_id != box.id or info.name != record['name']:
        raise ValueError('Snapshot source mismatch')
    return record


async def acceptance(manager):
    from opensandbox.models.sandboxes import SnapshotFilter
    marker = uuid.uuid4().hex
    filename = '/var/tmp/paperexec-'+marker
    stage = 'query'
    await manager.list_snapshots(SnapshotFilter(name='paperexec-'+marker, page_size=1))
    try:
        stage = 'create'
        async with disposable() as box:
            stage = 'write'
            await checked(box, ['python3','-I','-c','import sys; open(sys.argv[1],"x").write(sys.argv[2])',filename,marker])
            stage = 'snapshot'
            record = await capture(manager, box, 'acceptance')
            stage = 'release-source'
        stage = 'restore'
        async with disposable(record['id']) as restored:
            stage = 'verify'
            if restored.id == record['source'] or await checked(restored,['cat',filename]) != marker:
                raise ValueError('Restored marker did not match')
            stage = 'release-restored'
    except Exception as exc:
        raise ValueError(f'Snapshot acceptance failed at {stage}: {failure(exc)}') from None
    finally:
        await recover_pending(manager)
    result = dict(domain=executor.DOMAIN, verified_at=time.time(), restored=True, cleaned=True)
    write_json(directory()/'acceptance.json',result)
    return result


def failure(exc):
    code = getattr(exc,'status_code',None)
    return type(exc).__name__ + (f' HTTP {code}' if code else '')


async def manage(args):
    async with manager_session() as manager:
        if args.action == 'cleanup':
            await recover_pending(manager)
            return {'cleaned':True}
        if (directory()/'pending.json').exists():
            raise ValueError('Unconfirmed cleanup: run templates cleanup --confirm')
        if args.action == 'acceptance':
            return await acceptance(manager)
        from .environment_templates import operate
        return await operate(manager, args)


def command(args):
    if args.action == 'list':
        from .environment_templates import listing
        print(json.dumps(listing()))
        return 0
    if os.getenv('PAPEREXEC_STUDIO_ORIGIN') or not args.confirm:
        raise ValueError('Run this operator command outside Studio with --confirm')
    if args.action == 'build' and not args.profile:
        raise ValueError('Select --profile science or torch-cpu')
    if args.local_download and (args.action != 'build' or args.profile != 'science'):
        raise ValueError('--local-download requires templates build --profile science')
    if args.action in ('verify','delete') and not args.snapshot:
        raise ValueError('Specify the template ID from templates list with --snapshot')
    if (args.action != 'build' and (args.profile or args.replace)) or (args.snapshot and args.action not in ('delete','verify')):
        raise ValueError('Profile and replacement apply to build only; snapshot ID applies to verify/delete')
    with lock(directory()/'templates.lock', timeout=2):
        try:
            result = asyncio.run(manage(args))
        except (ValueError, TimeoutError):
            raise
        except Exception as exc:
            raise ValueError('OpenSandbox template operation not confirmed: '+failure(exc)) from None
    print(json.dumps(result))
    return 0
