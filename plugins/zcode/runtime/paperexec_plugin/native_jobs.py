"""Observe public host task receipts; never use host IDs as PIDs or execute log paths."""
import hashlib
import json
import os
from pathlib import Path
import re
import shlex

from .features import STATE, event
from .storage import lock, read_json, write_json

TERMINAL = {'completed', 'failed', 'stopped', 'killed', 'cancelled'}
HANDLE = re.compile(r'[A-Za-z0-9_-]{1,120}')
TIMER = re.compile(r'\s*sleep\s+(\d+(?:\.\d+)?)\s*;\s*tail\s+(?:-n\s*|-)(\d+)\s+([\w./-]+)\s*')
FILE_TEST = r'\[\s+-f\s+([\w./-]+)\s*\]'


def file_gate(observation, root):
    if observation.tool != 'Monitor' or len(observation.command) > 4096:
        return None
    gate = re.fullmatch(r'\s*until\s+([^;\n]+);\s*do\s+sleep\s+\d+;\s*done;\s*(.+)', observation.command, re.S)
    if not gate:
        return None
    if re.fullmatch(FILE_TEST + '(?:\\s*&&\\s*' + FILE_TEST + ')*', gate[1]):
        names, mode = re.findall(FILE_TEST, gate[1]), 'regular'
    else:
        listing = re.fullmatch(r'ls\s+((?:[\w./-]+\s+)+)>/dev/null\s+2>&1', gate[1])
        if not listing:
            return None
        names, mode = listing[1].split(), 'exists'
    if len(names) > 16 or any(name.startswith('-') for name in names):
        return None
    paths = sorted({(Path(observation.cwd) / name).resolve() for name in names})
    if not all(path.is_relative_to(root) and path != root for path in paths):
        return None
    key = mode + ':' + '|'.join(str(path.relative_to(root)) for path in paths)
    return key, paths, gate[2]


def inspection_only(suffix):
    if re.search(r'[\n\r`&<>(){}\\]', suffix):
        return False
    parts = re.split(r'[;|]', suffix)
    loop = False
    for part in parts:
        try:
            words = shlex.split(part)
        except ValueError:
            return False
        if words[:1] == ['for'] and not loop and re.fullmatch(r'for\s+\w+\s+in(?:\s+[\w./-]+)+', part.strip()):
            loop = True
            continue
        if loop and words == ['done']:
            loop = False
            continue
        if loop and words[:1] == ['do']:
            words = words[1:]
        if not words or words[0] not in ('echo', 'grep', 'head', 'tail', 'cat'):
            return False
    return not loop


def ledger(root, session):
    return root / STATE / 'native-jobs' / (hashlib.sha256(session.encode()).hexdigest() + '.json')


def watcher_key(observation, root):
    args = observation.arguments or {}
    if not ((observation.tool == 'Bash' and args.get('run_in_background') is True) or observation.tool == 'Monitor'):
        return None
    match = TIMER.fullmatch(observation.command)
    if not match:
        return None
    path = (Path(observation.cwd) / match[3]).resolve()
    if path.is_relative_to(root):
        return f'{path.relative_to(root)}:{match[2]}:{match[1]}'
    return None


def record(root, session, handle, status, known_only=False, first_only=False, **facts):
    if not session or not isinstance(handle, str) or not HANDLE.fullmatch(handle):
        return None
    path = ledger(root, session)
    with lock(path.with_suffix('.lock')):
        jobs = read_json(path, {})
        prior = jobs.get(handle, {})
        if (known_only and not prior) or (first_only and prior):
            return None
        row = {**prior, **{key: val for key, val in facts.items() if isinstance(val, str) and 0 < len(val) <= 1024 and val.isprintable()}, 'id': handle,
               'session': session, 'status': prior['status'] if prior.get('status') in TERMINAL else status}
        if row != prior:
            jobs[handle] = row
            write_json(path, jobs)
        if prior.get('status') != row['status']:
            event(root, 'wait', 'native_terminal' if row['status'] in TERMINAL else 'native_registered',
                  native_id=handle, session=session, status=row['status'], phase=row.get('phase', os.environ.get('PAPEREXEC_PLUGIN_HOST_PHASE', 'interactive')))
            return row['status']
    return None


def stream_receipt(root, value, session, phase=None):
    if not isinstance(value, dict) or not session or value.get('session_id') != session or value.get('parent_tool_use_id'):
        return
    if value.get('type') == 'user' and isinstance(value.get('tool_use_result'), dict):
        handle = value['tool_use_result'].get('backgroundTaskId')
        if not isinstance(handle, str) or not HANDLE.fullmatch(handle):
            return
        content = value.get('message', {}).get('content') if isinstance(value.get('message'), dict) else None
        for item in content if isinstance(content, list) else []:
            if not isinstance(item, dict) or item.get('type') != 'tool_result' or not isinstance(item.get('content'), str):
                continue
            prefix = f'Command running in background with ID: {handle}. Output is being written to: '
            if item['content'].startswith(prefix):
                path = item['content'][len(prefix):].partition('. You will be notified')[0]
                if Path(path).name == handle + '.output' and Path(path).is_absolute():
                    record(root, session, handle, 'running', output_file=path, phase=phase)
        return
    if value.get('type') != 'system':
        return
    kind, handle = value.get('subtype'), value.get('task_id')
    if kind == 'task_started' and value.get('is_backgrounded') is True:
        record(root, session, handle, 'running', tool_use_id=value.get('tool_use_id'), phase=phase)
    elif kind == 'task_updated' and isinstance(value.get('patch'), dict) and value['patch'].get('is_backgrounded') is True:
        record(root, session, handle, 'running', tool_use_id=value.get('tool_use_id'), phase=phase)
    elif kind == 'task_updated' and isinstance(value.get('patch'), dict) and isinstance(value['patch'].get('status'), str) and value['patch']['status'] in TERMINAL:
        record(root, session, handle, value['patch']['status'], known_only=True)
    elif kind == 'task_notification' and isinstance(value.get('status'), str) and value['status'] in TERMINAL:
        path = value.get('output_file')
        background = isinstance(path, str) and isinstance(handle, str) and Path(path).name == handle + '.output'
        record(root, session, handle, value['status'], known_only=not background, output_file=path, phase=phase)


def zcode_receipt(root, observation):
    if observation.name != 'PostToolUse' or observation.outcome in {'failed', 'interrupted'}:
        return ''
    if observation.tool not in {'Bash', 'TaskStop'} or not observation.tool_id:
        return ''
    result = json.loads(observation.response)
    if not isinstance(result, dict) or result.get('stdoutTruncated') or result.get('stderrTruncated'):
        return ''
    args = observation.arguments or {}
    if observation.tool == 'TaskStop':
        handle = result.get('task_id')
        if (isinstance(handle, str) and handle == args.get('task_id', args.get('shell_id'))
                and result.get('task_type') == 'local_bash'
                and str(result.get('message', '')).startswith(f'Successfully stopped task: {handle} (')):
            record(root, observation.session, handle, 'stopped', known_only=True)
        return ''
    handle = result.get('backgroundTaskId')
    if (args.get('run_in_background') is not True or result.get('status') != 'backgrounded'
            or not isinstance(handle, str) or not re.fullmatch(r'exec_[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}', handle)):
        return ''
    if record(root, observation.session, handle, 'backgrounded', first_only=True, kind='process',
              output_file=result.get('rawOutputPath'), tool_use_id=observation.tool_id):
        return (f'ZCode reported background task {handle}. jobs shows its last observed state, not liveness. '
                'Do not relaunch it or pass its handle to plugin wait. Check actual outputs before reporting.')
    return ''


def hook_receipt(root, observation, marker):
    if observation.host == 'zcode':
        return zcode_receipt(root, observation)
    if observation.host == 'claude-code' and observation.tool == 'Read' and observation.outcome not in {'failed','interrupted'}:
        path = (observation.arguments or {}).get('file_path')
        if not isinstance(path, str) or not path.endswith('.output'):
            return ''
        handle = Path(path).stem
        job = read_json(ledger(root, observation.session), {}).get(handle, {})
        if not job or job['status'] != 'running' or not (job.get('output_file') == path or
                (Path(path).parent.name == 'tasks' and observation.session in Path(path).parts)):
            return ''
        key = [handle, hashlib.sha256(observation.response.encode()).hexdigest()]
        prior = marker.get('native_read', {})
        count = prior.get('count', 0) + 1 if prior.get('key') == key else 1
        marker['native_read'] = {'key': key, 'count': count}
        if count == 4:
            event(root, 'wait', 'idle_hint', native_id=handle, repeated_observations=count)
            return f'Host task {handle}: reading the same output returned no change. Use its completion notification or do independent work.'
        return ''
    if observation.host != 'claude-code' or observation.tool not in {'Bash','Monitor','TaskOutput'}:
        return ''
    response = json.loads(observation.response)
    if not isinstance(response, dict) or observation.outcome in {'failed','interrupted'}:
        return ''
    if observation.tool == 'TaskOutput':
        task = response.get('task')
        if isinstance(task, dict) and isinstance(task.get('status'), str) and task['status'] in TERMINAL:
            record(root, observation.session, task.get('task_id'), task['status'])
        return ''
    handle = response.get('backgroundTaskId') if observation.tool == 'Bash' else response.get('taskId')
    if not isinstance(handle, str) or not HANDLE.fullmatch(handle):
        return ''
    key = watcher_key(observation, root)
    gate = file_gate(observation, root)
    record(root, observation.session, handle, 'running', kind='watcher' if key or observation.tool == 'Monitor' else 'process',
           watcher_key=key or (gate[0] if gate else None), execution=os.environ.get('PAPEREXEC_PLUGIN_EXECUTION_ID'), phase=os.environ.get('PAPEREXEC_PLUGIN_HOST_PHASE'),
           output_file=response.get('outputFile') or response.get('output_file'), tool_use_id=observation.tool_id)
    if read_json(ledger(root, observation.session), {}).get(handle, {}).get('status') in TERMINAL:
        return ''
    if marker.get('native_notified'):
        return ''
    marker['native_notified'] = True
    return (f'Host task {handle} is already registered. Use its existing completion notification; '
            'do independent work or yield. Do not create sleep/tail timers or poll the same output. '
            'Native handles are not plugin run IDs.')


def duplicate(root, observation):
    if os.environ.get('PAPEREXEC_PLUGIN_HOST_ENABLED') != '1':
        return {}
    key = watcher_key(observation, root)
    gate = file_gate(observation, root) if not key else None
    if gate and inspection_only(gate[2]):
        key = gate[0]
        if all(path.is_file() for path in gate[1]):
            event(root, 'wait', 'already_ready_watcher_avoided', targets=len(gate[1]))
            return decline('All requested files are already present. Run the inspection after `done;` directly; do not start a completion watcher.')
    if not key:
        return {}
    for row in read_json(ledger(root, observation.session), {}).values():
        if (row.get('watcher_key') == key and row['status'] == 'running' and row.get('execution') == os.environ.get('PAPEREXEC_PLUGIN_EXECUTION_ID')
                and row.get('phase') == os.environ.get('PAPEREXEC_PLUGIN_HOST_PHASE')):
            event(root, 'wait', 'duplicate_watcher_avoided', native_id=row['id'])
            return decline(f"Watcher {row['id']} already observes this condition. Use its existing notification; run any additional inspection directly afterwards.")
    return {}


def decline(reason):
    return {'hookSpecificOutput': {'hookEventName':'PreToolUse', 'permissionDecision':'deny', 'permissionDecisionReason':reason}}


def jobs_command(args):
    root = Path(args.workspace)
    plugin = []
    for path in sorted((root/'.reprostate/runs').glob('run-*/job.json')):
        job = read_json(path, {})
        plugin.append({key: job.get(key) for key in ('run_id','status','exitcode_file','stdout','stderr','artifacts')})
    native = [row for path in sorted((root/STATE/'native-jobs').glob('*.json')) for row in read_json(path, {}).values()]
    for row in native:
        row.update(status_basis='last_observed_host_receipt', liveness='not_observed' if row['status'] not in TERMINAL else 'terminal_receipt')
    print(json.dumps({'plugin': plugin, 'native': native, 'scope': 'last observed host state; no process discovery or control'}))
    return 0
