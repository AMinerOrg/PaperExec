"""Bind verified environments to a task and executor, never to Studio globally."""
import hashlib
from datetime import datetime
import json
import os
from pathlib import Path
import re
import sys
import uuid

from . import dependencies, executor, resources
from .storage import config, read_json, relative_output, write_json


PYTHON = ('python', 'python3', 'python.exe', 'python3.exe')


def python_command(value):
    return value.lower() in PYTHON or os.path.normcase(value) == os.path.normcase(sys.executable)


def folder(root, ident):
    token = hashlib.sha256(config(root)['task_id'].encode()).hexdigest()[:16]
    return '.venv-paperexec-' + token + '-' + ident


def binding(root, target, restore=False, *, history=None, ssh_target=None):
    if history is None:
        from .features import records
        history = records(root / '.reprostate/runs.jsonl')
    for row in reversed(history):
        if target=='ssh' and row.get('ssh_target')!=(ssh_target or os.getenv('PAPEREXEC_SSH_TARGET')):
            continue
        name = row.get('environment_snapshot', '')
        if row.get('executor') != target or row.get('scope') != 'setup' or not row.get('environment_id'):
            continue
        if row.get('returncode') != 0 or row.get('cancelled') or row.get('timed_out'):
            if restore or row.get('extends_environment'):
                continue
            return dict(status='setup_failed')
        match = re.fullmatch(r'environment/packages-([a-f0-9]{12})\.json', name)
        path = root / name
        checksum = next((item.get('sha256') for item in row['artifacts'] if item['path'] == name), None)
        if (not match or match[1] != row['environment_id'] or path.resolve() != path or not path.is_file()
                or path.stat().st_size > 1024 * 1024 or executor.fingerprint(path) != checksum):
            return dict(status='invalid_snapshot')
        snapshot = read_json(path, {})
        if snapshot.get('schema') != 1 or snapshot.get('mode') not in ('base','inherit','isolated'):
            return dict(status='invalid_snapshot')
        remote = target in ('opensandbox','ssh')
        directory = folder(root, match[1])
        python = directory + ('/Scripts/python.exe' if not remote and os.name == 'nt' else '/bin/python')
        state = dict(status='ready', snapshot=name, sha256=checksum, mode=snapshot['mode'],
                     checks=snapshot['checks'], python=snapshot['python'], profile=snapshot['profile'],
                     interpreter=python, packages=snapshot['packages'], inputs=snapshot.get('inputs', {}),
                     accelerator=snapshot.get('accelerator'), base_source=snapshot.get('base_source'))
        if target=='ssh':
            state['instance_tag'] = row.get('ssh_target')
            if snapshot['mode']=='base':
                state.update(interpreter='python3',python_path=snapshot.get('python_path'),read_only=True)
        elif remote:
            instance = row.get('remote', {}).get('instance')
            if not instance or executor.idle_lease(root).get('id') != instance:
                state['status'] = 'instance_unavailable'
            else:
                state['instance_tag'] = executor.instance_tag(instance)
            if snapshot['mode'] == 'base':
                state['interpreter'] = 'python3'
        elif (not (root / python).is_file() or (root / directory).resolve() != root / directory
              or not (root / directory / 'pyvenv.cfg').is_file()):
            state['status'] = 'environment_missing'
        for source, digest in snapshot.get('inputs', {}).items():
            source_path = root / relative_output(root, source)
            if (source_path.resolve() != source_path or not source_path.is_file()
                    or source_path.stat().st_size > 1024 * 1024 or executor.fingerprint(source_path) != digest):
                state['status'] = 'requirements_changed'
                break
        return state
    return dict(status='not_configured')


def apply_accelerator(facts, state):
    if facts is not None and state.get('status') == 'ready' and state.get('accelerator'):
        backend, visible = state['accelerator']
        facts.update(gpu=visible[0] if visible else None, acceleration=backend,
                     accelerated_devices=visible, acceleration_source='task')


def inspect_environment(args):
    root = Path(args.workspace)
    target = os.getenv('PAPEREXEC_EXECUTOR') or args.executor or 'local'
    state = binding(root, target)
    packages = state.pop('packages', {})
    files = dependencies.discover(root, args.directory)
    recommended = dependencies.profile(files)
    if args.select:
        if target != 'opensandbox':
            raise ValueError('Image selection requires the OpenSandbox executor')
        selected = recommended if args.select == 'auto' else args.select
        constraints = [item['python'] for item in files if item.get('python')]
        image = executor.image_for(root, selected, constraints)
        if args.select == 'torch-cpu' and not os.getenv('PAPEREXEC_TORCH_CPU_IMAGE') and not image.startswith('snapshot://'):
            raise ValueError('Configure PAPEREXEC_TORCH_CPU_IMAGE or a compatible verified template first')
        if os.getenv('PAPEREXEC_SANDBOX_IMAGE') and args.select != 'auto':
            raise ValueError('An explicit PAPEREXEC_SANDBOX_IMAGE overrides profile selection')
        if executor.idle_lease(root).get('image', image) != image:
            raise ValueError('Image change requires releasing the current instance; preserve outputs first')
        write_json(root / '.reprostate/plugin/image-profile.json', dict(profile=selected,requires_python=constraints))
    for row in files:
        if 'packages' in row and state['status'] == 'ready':
            row['absent'] = sorted(set(row['packages']) - packages.keys())
    if target == 'ssh':
        from . import ssh_profiles
        facts = ssh_profiles.observations(refresh=getattr(args,'diagnose',False))
    elif target == 'local':
        facts = resources.observe(root, check_gpu=True)
    else:
        facts = executor.idle_lease(root).get('resources')
    apply_accelerator(facts, state)
    actions = ['setup']
    if target == 'ssh':
        actions = ['reuse'] if state['status']=='ready' else ['verify_existing']
        if facts.get('bootstrap')!='unavailable':
            actions.append('setup')
        actions.append('diagnose')
    if target == 'opensandbox':
        actions.extend(['select_image','sandbox_probe'])
    if binding(root, target, restore=True).get('snapshot'):
        actions.append('restore')
    print(json.dumps(dict(executor=target, resources=facts, declarations=files, environment=state, actions=actions,
                          recommended_profile=recommended, image=executor.image_for(root) if target == 'opensandbox' else None), ensure_ascii=False))
    return 0


def guard_setup(root, target, options, packages, info):
    from .features import records
    from . import ssh_profiles
    record = ssh_profiles.load(target)
    facts = record['resources']
    if facts.get('bootstrap')=='virtualenv':
        options['bootstrap'] = 'virtualenv'
    if facts.get('bootstrap') == 'unavailable':
        if options.get('mode') in ('inherit','isolated') or options.get('wheels'):
            raise ValueError('BOOTSTRAP_UNAVAILABLE: isolation unavailable; verify existing packages in auto mode or select another Python')
        options['cannot_create'] = True
    runtime = [target, executor.fingerprint(Path(__file__).with_name('env_worker.py')),
               executor.fingerprint(Path(__file__).with_name('ssh_science.py')),
               {key:facts.get(key) for key in ('python','pip','venv','ensurepip','bootstrap','packages')}]
    fingerprint = lambda value: hashlib.sha256(json.dumps(value,sort_keys=True).encode()).hexdigest()
    info.update(bootstrap_key=fingerprint(runtime), setup_key=fingerprint([runtime,options,packages]))
    for row in reversed(records(root/'.reprostate/runs.jsonl')):
        if row.get('scope') != 'setup' or row.get('ssh_target') != target:
            continue
        if row.get('returncode') == 0:
            break
        if row.get('cancelled') or row.get('timed_out'):
            continue
        signature = row.get('error_signature') or ''
        if re.fullmatch(r'run-\d+',row.get('run_id','')):
            log = root/'.reprostate/runs'/row['run_id']/'stderr.log'
            if log.resolve()==log and log.is_file():
                with log.open('rb') as stream:
                    stream.seek(max(0,log.stat().st_size-16384))
                    signature += '\n'+stream.read(16384).decode('utf-8','replace')
        prerequisite = any(label in signature for label in ('BOOTSTRAP_UNAVAILABLE', "No module named 'pip'", 'Permission denied', 'No space left'))
        invalid = any(label in signature for label in ('ResolutionImpossible', 'Invalid dependency file', 'Unsatisfied dependencies', 'Invalid requirement','Use a reviewed list of Python package specifiers'))
        if prerequisite and row.get('bootstrap_key') == info['bootstrap_key'] and (not options.get('cannot_create') or row.get('setup_key')==info['setup_key']):
            try:
                if record.get('checked_at',0) > datetime.fromisoformat(row.get('finished_at','')).timestamp():
                    continue
            except (ValueError, TypeError, OverflowError, OSError):
                pass
            raise ValueError('SETUP_UNCHANGED: change the failing prerequisite or dependency, then run environment --diagnose')
        if invalid and row.get('setup_key') == info['setup_key']:
            raise ValueError('SETUP_UNCHANGED: correct the dependency list or change the selected environment before retrying')


def prepare(root, args, info):
    command = args.command[1:] if args.command[:1] == ['--'] else args.command
    remote = args.runner.name in ('opensandbox','ssh')
    if not args.setup:
        if args.restore_env or args.env_mode or args.check_import or args.offline or args.rebuild_env:
            raise ValueError('Environment preparation options require --setup')
        required = getattr(args, 'require_package', [])
        if not command or not python_command(command[0]):
            if args.task_env or required:
                raise ValueError('Use --task-env with a Python command')
            return
        state = binding(root, args.runner.name)
        if state['status'] == 'not_configured' and not args.task_env and not required:
            if remote and command[0] not in PYTHON:
                args.command = ['python3', *command[1:]]
            return
        if state['status'] == 'requirements_changed':
            raise ValueError('Dependency inputs changed; review and repeat setup before running')
        if state['status'] != 'ready':
            raise ValueError('Task environment '+state['status']+'; inspect environment, then run --setup --restore-env or repeat reviewed setup')
        missing = {re.sub('[-_.]+', '-', name.lower()) for name in required} - state['packages'].keys()
        if missing:
            raise ValueError('Missing task packages; review --setup first: ' + ', '.join(sorted(missing)))
        if command[1:3] == ['-m','pip']:
            raise ValueError('Use --setup to install packages; inspect the snapshot for installed versions')
        python = state['interpreter']
        if remote:
            args.runner.spec['environment_instance'] = state['instance_tag']
            if state.get('read_only'):
                args.runner.spec['base_guard'] = {key:state[key] for key in ('python','python_path','packages','checks')}
        info.update(task_python=python, bound_environment=state['snapshot'], environment_sha256=state['sha256'])
        args.command = [python if remote else str(root / python), *command[1:]]
        return
    if getattr(args, 'require_package', []):
        raise ValueError('Use --check-import for setup, --require-package for a run')
    if command and python_command(command[0]) and command[1:2] == ['-m']:
        command = command[2:]
    managed = command[:2] in (['pip','install'], ['pip3','install'])
    if not (managed or args.task_env or args.restore_env or args.env_mode or args.check_import or args.offline):
        return
    options = dict(mode=args.env_mode or 'auto', checks=args.check_import, files={}, remote=remote,
                   restore=args.restore_env, offline=args.offline)
    packages = []
    if args.restore_env:
        if command or args.env_mode or args.check_import:
            raise ValueError('Restore takes no command, mode or additional checks')
        prior = binding(root, args.runner.name, restore=True)
        if prior['status'] == 'requirements_changed':
            raise ValueError('Dependency inputs changed; review a new setup instead of restoring stale packages')
        if not prior.get('snapshot'):
            raise ValueError('No verified environment snapshot for this executor')
        options.update(mode=prior['mode'], checks=prior['checks'], files={prior['snapshot']:prior['sha256']})
    elif managed and len(command) > 2:
        tokens = iter(command[2:])
        for token in tokens:
            if token in ('-r', '--requirement'):
                name = relative_output(root, next(tokens, ''))
                path = root / name
                if not path.is_file() or path.stat().st_size > 1024 * 1024 or path.resolve() != path:
                    raise ValueError('Use a reviewed requirements file inside the workspace (at most 1 MiB)')
                options['files'][name] = executor.fingerprint(path)
            elif token == '--no-index':
                options['offline'] = True
            elif token in ('-q','--quiet'):
                continue
            elif token.startswith('-') or '/' in token or '@' in token or '\\' in token:
                raise ValueError('Use simple package specifiers or -r FILE; no paths, URLs or installer overrides')
            else:
                packages.append(token)
        if not packages and not options['files']:
            raise ValueError('A package or -r FILE is required')
    else:
        raise ValueError('Use --setup -- python -m pip install -r FILE')
    if args.rebuild_env and args.restore_env:
        raise ValueError('Choose restore or rebuild, not both')
    if managed and not args.rebuild_env and not args.restore_env:
        prior = binding(root, args.runner.name, restore=True)
        if prior['status'] in ('invalid_snapshot','requirements_changed'):
            raise ValueError('Previous dependency inputs changed; review and use --rebuild-env for a fresh setup')
        if prior.get('snapshot'):
            options['prior_inputs'] = prior['inputs']
            options['checks'] = list(dict.fromkeys([*prior['checks'], *options['checks']]))
            options['inherited'] = {key:value for key,value in prior['packages'].items() if key != 'pip'}
            info['extends_environment'] = prior['snapshot']
    if len(options['checks']) > 32 or any(not re.fullmatch(r'[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*', name) for name in options['checks']):
        raise ValueError('Use --check-import with individual module names')
    if args.runner.name == 'ssh':
        options['ssh'] = True
        if options['offline']:
            options['wheels'] = {path:digest for path,digest in args.runner.spec['inputs'].items() if path.endswith('.whl')}
        guard_setup(root, args.runner.spec['target'], options, packages, info)
    ident = uuid.uuid4().hex[:12]
    name = relative_output(root, 'environment/packages-' + ident + '.json')
    options.update(snapshot=name, folder=folder(root, ident), torch_probe=resources.TORCH_PROBE)
    args.artifact.append(name)
    if remote:
        for source, checksum in options['files'].items():
            if args.runner.spec['inputs'].get(source) != checksum:
                raise ValueError('Approve --upload for setup input: '+source)
        args.runner.spec['outputs'].append(name)
        args.runner.spec['environment_setup'] = True
        launch = ['python3', '-I', 'env_worker.py']
    else:
        launch = [sys.executable, '-I', str(Path(__file__).with_name('env_worker.py'))]
    info.update(environment_snapshot=name, environment_id=ident, environment_mode=options['mode'])
    args.command = [*launch, json.dumps(options, separators=(',', ':')), *packages]
