"""Build and verify operator-owned templates using only the fixed scientific recipes."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

from . import executor, sandbox_snapshots as snapshots
from .storage import lock, read_json, write_json


WHEELS = '/opt/paperexec/wheels'
MARKER = '/opt/paperexec/template.json'
PROFILES = ('science', 'torch-cpu')
PREFIX = 'snapshot://'


def registry():
    path = snapshots.directory()/'registry.json'
    if not path.exists():
        return dict(schema=1, domain=executor.DOMAIN, templates={}, active={})
    data = read_json(path, {})
    if (not isinstance(data, dict) or data.get('schema') != 1 or data.get('domain') != executor.DOMAIN
            or not isinstance(data.get('templates'), dict) or not isinstance(data.get('active'),dict)):
        raise ValueError('Template registry invalid or belongs to another service')
    return data


def listing():
    data = registry()
    return dict(domain=data['domain'], active=data['active'], pending=(snapshots.directory()/'pending.json').exists(),
                templates=[{key:row[key] for key in ('id','profile','python','version','state','verified_at','digest')}
                           for row in data['templates'].values()])


def verified(data, ident):
    record = data['templates'].get(ident,{})
    if (ident and record.get('id') == ident and record.get('domain') == executor.DOMAIN
            and record.get('profile') in PROFILES and record.get('state') == 'verified'
            and record.get('verified_at') and re.fullmatch('[0-9a-f]{64}',record.get('digest',''))):
        return record


def select(data, profile, constraints):
    record = verified(data,data['active'].get(profile))
    if not record or record['profile'] != profile:
        return None
    if constraints:
        try:
            try:
                from packaging.specifiers import SpecifierSet
            except ImportError:
                from pip._vendor.packaging.specifiers import SpecifierSet
            if not all(record['python'] in SpecifierSet(spec) for spec in constraints):
                return None
        except (ImportError, TypeError, ValueError):
            return None
    return PREFIX+record['id']


async def available_source(image):
    if not image.startswith(PREFIX):
        return image
    ident = image[len(PREFIX):]
    record = verified(registry(),ident)
    if not record:
        raise ValueError('Selected template changed; inspect environment again')
    async with snapshots.manager_session() as manager:
        try:
            info = await manager.get_snapshot(ident)
        except Exception as exc:
            if getattr(exc,'status_code',None) != 404:
                raise
        else:
            if info.name != record['name'] or info.sandbox_id != record['source']:
                raise ValueError('Selected template identity mismatch')
            if info.status.state.lower() == 'ready':
                return image
            if info.status.state.lower() not in ('failed','deleted','deleting'):
                raise ValueError('Template status not yet confirmed')
    with lock(snapshots.directory()/'templates.lock', timeout=2):
        data = registry()
        if data['templates'].get(ident) == record:
            data['templates'][ident]['state'] = 'unavailable'
            write_json(snapshots.directory()/'registry.json',data)
    return executor.configured_image(record['profile'])


async def restore(image, options):
    from opensandbox import Sandbox
    record = verified(registry(),image[len(PREFIX):])
    if not record:
        raise ValueError('Template must be verified before use')
    box = await Sandbox.create(snapshot_id=record['id'], **options,
                               env={'PAPEREXEC_IMAGE_PROFILE':record['profile'], 'PAPEREXEC_WHEELHOUSE':WHEELS})
    try:
        if await snapshots.checked(box,['cat', MARKER]) != record['digest']:
            raise ValueError('Restored template marker mismatch; verify it before use')
        return box
    except BaseException:
        try:
            await box.kill()
        finally:
            await box.close()
        raise


def recipe(profile, facts):
    directory = Path(__file__).resolve().parents[4]/'sandbox/images'
    if not (directory/'science-v1.txt').is_file():
        raise ValueError('Build templates with the operator CLI from the full paperexec checkout')
    python = '.'.join(facts['python'].split('.')[:2])
    if python not in ('3.11','3.12') or facts['platform'] != 'Linux' or facts['architecture'] != 'x86_64':
        raise ValueError('Template requires Linux x86_64 Python 3.11 or 3.12')
    if not all(facts.get(key) for key in ('pip','venv','ensurepip')):
        raise ValueError('Base image lacks pip, venv or ensurepip')
    if facts['disk_free'] < (4 if profile == 'torch-cpu' else 2)*1024**3:
        raise ValueError('Insufficient free space to stage wheels and install the template')
    requirements = (directory/'science-v1.txt').read_text(encoding='utf-8').splitlines()
    if not requirements or not all(re.fullmatch(r'[A-Za-z0-9_.-]+==[0-9.]+', item) for item in requirements):
        raise ValueError('Invalid pinned science recipe')
    modules = ['numpy','scipy','pandas','pyarrow','sklearn','statsmodels.api','matplotlib','seaborn',
               'sympy','PIL','pypdf','openpyxl','yaml','requests','httpx','tqdm','psutil','packaging','pytest']
    downloads = requirements.copy()
    if profile == 'torch-cpu':
        suffix = '-py312' if python == '3.12' else ''
        wheel = (directory/f'torch-cpu-v1{suffix}.txt').read_text(encoding='utf-8').strip()
        abi = 'cp'+python.replace('.','')
        match = re.fullmatch(r'torch @ https://download-r2\.pytorch\.org/whl/cpu/torch-([0-9.]+)%2Bcpu-'
                             +abi+'-'+abi+r'-manylinux_2_28_x86_64\.whl#sha256=[0-9a-f]{64}',wheel)
        if not match:
            raise ValueError('Expected a pinned CPU wheel matching the base Python ABI')
        downloads.append(wheel)
        requirements.append('torch=='+match[1]+'+cpu')
        modules.append('torch')
    digest = hashlib.sha256(json.dumps([profile, facts['python'], downloads, modules]).encode()).hexdigest()
    return dict(profile=profile, python=facts['python'], downloads=downloads, requirements=requirements,
                modules=modules, version='v1', digest=digest)


VERIFY = '''
import hashlib, importlib, importlib.metadata, json, platform, sys
from pathlib import Path
params = json.loads(sys.argv[1])
if platform.python_version() != params['python']:
    raise SystemExit('Python changed')
for spec in params['requirements']:
    name, version = spec.split('==')
    if importlib.metadata.version(name) != version:
        raise SystemExit('Version mismatch')
for module in params['modules']:
    importlib.import_module(module)
if 'numpy' in params['modules']:
    import numpy
    if numpy.dot([1,2], [3,4]) != 11:
        raise SystemExit('Numerical check failed')
if 'torch' in params['modules']:
    import torch
    if torch.version.cuda is not None or torch.arange(4).sum().item() != 6:
        raise SystemExit('CPU tensor check failed')
packages = sorted((item.name, item.version) for item in importlib.metadata.distributions() if item.name)
wheels = sorted((item.name, item.stat().st_size) for item in Path(params['wheels']).glob('*.whl'))
if not wheels:
    raise SystemExit('Missing wheelhouse')
print(hashlib.sha256(json.dumps([packages, wheels]).encode()).hexdigest())
'''


async def verify_box(box, record):
    await snapshots.checked(box,['python3','-I','-m','pip','check'],60)
    params = {key:record[key] for key in ('python','modules','requirements')}
    signature = await snapshots.checked(box,['python3','-I','-c',VERIFY,json.dumps(dict(params,wheels=WHEELS))],90)
    if not re.fullmatch('[a-f0-9]{64}',signature):
        raise ValueError('Missing environment fingerprint')
    return signature


def download_wheels(plan, directory):
    version = '.'.join(plan['python'].split('.')[:2])
    abi = 'cp' + version.replace('.', '')
    platforms = [f'manylinux_2_{minor}_x86_64' for minor in range(28, 16, -1)] + ['manylinux2014_x86_64']
    targets = [token for platform in platforms for token in ('--platform', platform)]
    env = {key:value for key,value in os.environ.items() if not key.upper().startswith('PIP_')}
    env['PIP_CONFIG_FILE'] = os.devnull
    command = [sys.executable, '-I', '-m', 'pip', '--disable-pip-version-check', '--no-input', 'download',
               '--only-binary=:all:', '--python-version', version, '--implementation', 'cp', '--abi', abi,
               *targets, '--dest', str(directory), '--retries', '2', '--timeout', '25', *plan['downloads']]
    result = subprocess.run(command, env=env, capture_output=True, timeout=720)
    if result.returncode or not any(directory.glob('*.whl')):
        raise ValueError('Local Linux wheel download failed; check local pip, PyPI access and recipe compatibility')


async def stage_wheels(box, plan):
    from opensandbox.models.filesystem import WriteEntry
    with tempfile.TemporaryDirectory() as folder:
        directory = Path(folder)
        await asyncio.to_thread(download_wheels, plan, directory)
        wheels = sorted(directory.glob('*.whl'))
        print(f'Uploading {len(wheels)} Linux wheels for remote installation', file=sys.stderr, flush=True)
        for index, wheel in enumerate(wheels, 1):
            if not re.fullmatch(r'[A-Za-z0-9_.+-]+\.whl', wheel.name) or wheel.is_symlink() or wheel.stat().st_size > executor.LIMIT:
                raise ValueError('Unexpected local wheel name, link or size')
            target = WHEELS + '/' + wheel.name
            digest = executor.fingerprint(wheel)
            if wheel.stat().st_size > 8 * 1024**2:
                print(f'{index}/{len(wheels)}: {wheel.name}', file=sys.stderr, flush=True)
            await box.files.write_files([WriteEntry(path=target, data=wheel.read_bytes(), mode=0o644)])
            if await executor.remote_digest(box, target) != digest:
                raise ValueError('Transferred wheel checksum mismatch')
        print('Wheel checksums verified; installing offline', file=sys.stderr, flush=True)


async def provision(box, plan, local_download=False):
    pip = ['python3','-I','-m','pip','--disable-pip-version-check','--no-input','--no-cache-dir']
    await snapshots.checked(box,['mkdir','-p',WHEELS])
    if local_download:
        await stage_wheels(box, plan)
    else:
        await snapshots.checked(box,[*pip,'download','--only-binary=:all:','--retries','1','--timeout','25',
                                      '--dest',WHEELS,*plan['downloads']],600)
    await snapshots.checked(box,[*pip,'install','--no-index','--only-binary=:all:','--find-links',WHEELS,
                                  *plan['requirements']],420)
    plan['fingerprint'] = await verify_box(box,plan)
    await snapshots.checked(box,['python3','-I','-c','import sys; open(sys.argv[1],"x").write(sys.argv[2])',
                                  MARKER,plan['digest']])


async def validate(manager, record):
    info = await snapshots.wait_ready(manager,record['id'])
    if info.sandbox_id != record['source'] or info.name != record['name']:
        raise ValueError('Template identity changed')
    async with snapshots.disposable(record['id'], 300) as box:
        if (await snapshots.checked(box,['cat',MARKER]) != record['digest']
                or await verify_box(box,record) != record['fingerprint']):
            raise ValueError('Restored template differs from the verified builder')
    record.update(state='verified', verified_at=time.time())


async def build(manager, data, profile, local_download=False):
    receipt = read_json(snapshots.directory()/'acceptance.json',{})
    if receipt.get('domain') != executor.DOMAIN or not receipt.get('restored') or not receipt.get('cleaned'):
        raise ValueError('Run templates acceptance --confirm successfully before building')
    stage = 'base image'
    try:
        async with snapshots.disposable(seconds=1500, transfer_timeout=120 if local_download else None) as box:
            plan = recipe(profile,await executor.inspect_instance(box))
            stage = 'wheel download, installation or validation'
            await provision(box,plan,local_download)
            stage = 'snapshot capture'
            record = await snapshots.capture(manager,box,profile)
            record.update(plan, image=snapshots.BASE_IMAGE)
        stage = 'restore validation'
        await validate(manager,record)
        data['templates'][record['id']] = record
        data['active'][profile] = record['id']
        write_json(snapshots.directory()/'registry.json',data)
        return dict(id=record['id'], profile=profile, verified=True, python=record['python'])
    except Exception as exc:
        detail = str(exc) if type(exc) is ValueError else snapshots.failure(exc)
        raise ValueError(f'Template build failed at {stage}: {detail}') from None
    finally:
        await snapshots.recover_pending(manager)


async def operate(manager,args):
    data = registry()
    path = snapshots.directory()/'registry.json'
    if args.action == 'build':
        if args.profile in data['active'] and not args.replace:
            raise ValueError('Active template exists; use --replace to build a new version')
        return await build(manager,data,args.profile,args.local_download)
    record = data['templates'].get(args.snapshot)
    if not record or record['domain'] != executor.DOMAIN or record['id'] != args.snapshot:
        raise ValueError('Not a locally managed template for this service')
    if args.action == 'verify':
        try:
            await validate(manager,record)
        except Exception:
            record['state'] = 'unverified'
            write_json(path,data)
            raise
    elif args.action == 'delete':
        for lease_path in (executor.HOME/'leases').glob('*.json'):
            lease = read_json(lease_path,{})
            if lease.get('image') == 'snapshot://'+args.snapshot and lease.get('expires',0)>time.time():
                raise ValueError('Release the active task instance before deleting its template')
        record['state'] = 'deleting'
        write_json(path,data)
        await snapshots.delete_owned(manager,record)
        if data['active'].get(record['profile']) == args.snapshot:
            del data['active'][record['profile']]
        del data['templates'][args.snapshot]
    write_json(path,data)
    return listing()
