from importlib import import_module
from functools import lru_cache
import time
import os
from pathlib import Path
import re
import subprocess
import sys


PLUGIN = Path(__file__).resolve().parents[2] / 'plugins' / 'claude-code'
compute = import_module('plugins.claude-code.runtime.paperexec_plugin.compute')
ledger = import_module('plugins.claude-code.runtime.paperexec_plugin.stage_records')
executor = ledger.executor
ssh_profiles = import_module('plugins.claude-code.runtime.paperexec_plugin.ssh_profiles')
downloads = ledger.downloads
portfolio = ledger.portfolio
STATE = ledger.STATE
RUN_ID = ledger.RUN_ID
inside = ledger.inside
task = ledger.task
read_json = ledger.read_json
job_status = ledger.job_status
material_inventory = ledger.material_inventory
display_materials = ledger.display_materials
selected_files = ledger.selected_files
archive_stage = ledger.archive_stage


def ssh_running(root):
    for folder in inside(root,STATE+'/runs').glob('run-*'):
        if not RUN_ID.fullmatch(folder.name):
            continue
        base = f'{STATE}/runs/{folder.name}'
        if inside(root,base+'/manifest.json').exists() or inside(root,base+'/exitcode').exists():
            continue
        remote = read_json(root,base+'/remote.json')
        job = read_json(root,base+'/job.json')
        if remote.get('executor')=='ssh' and remote.get('state') in ('uploading','launching','running','reconnecting','exited'):
            return True
        if job.get('executor')=='ssh' and ledger.job_status(root,base,job)=='running':
            return True
    return False


def unsettled_runs(root):
    pending = []
    for folder in inside(root, STATE+'/runs').glob('run-*'):
        if not RUN_ID.fullmatch(folder.name):
            continue
        base = f'{STATE}/runs/{folder.name}'
        if inside(root, base+'/manifest.json').is_file():
            manifest = read_json(root, base+'/manifest.json')
            if manifest.get('run_id') != folder.name or not isinstance(manifest.get('returncode'), int):
                pending.append(folder.name)
            continue
        if any(inside(root, base+'/'+name).exists() for name in ('job.json', 'remote.json', 'stdout.log', 'execution-info.json', 'exitcode')):
            pending.append(folder.name)
    return sorted(pending)


def host_checkpoint(row, checkpoint):
    root = Path(row['workspace'])
    cfg = task(root)
    if not cfg:
        return
    path = root / STATE / 'plugin/host-interruption.json'
    if path.resolve() != path or path.is_symlink():
        raise ValueError('Invalid host checkpoint location')
    if checkpoint is None:
        previous = read_json(root, STATE+'/plugin/host-interruption.json')
        if previous.get('session') != row['id'] or previous.get('task_id') != cfg['task_id']:
            return
        checkpoint = dict(previous, state='resumed')
    ledger.write_json(path, dict(checkpoint, session=row['id'], task_id=cfg['task_id']))


def associate_output(root, digest):
    with executor.lock(root / STATE / 'plugin/command.lock', timeout=5):
        data = ledger.snapshot(root)
        match = next((row for row in data['coverage'].values() if row.get('review_id')==digest), None)
        if not match or match.get('associated') or not data.get('taskId'):
            raise ValueError('候选关联已改变，请刷新后重新核对')
        name = STATE + '/plugin/output-associations.json'
        records = read_json(root, name)
        records[digest] = dict(match['candidate'], task=data['taskId'], confirmed_at=time.time(), source='owner_review')
        ledger.write_json(inside(root,name), records)


@lru_cache(maxsize=256)
def large_preview_digest(path, identity, interval):
    return executor.fingerprint(path)


def preview_digest(path):
    stat = path.stat()
    if stat.st_size < 2*1024**2:
        return executor.fingerprint(path)
    identity = stat.st_dev,stat.st_ino,stat.st_size,stat.st_mtime_ns,stat.st_ctime_ns
    return large_preview_digest(path,identity,int(time.monotonic()//30))


def snapshot(root, native_id=None):
    data = ledger.snapshot(root,native_id,fingerprint=preview_digest)
    kinds = {plan['plan_id']:plan.get('evidence_kind') for plan in data['plans']}
    for run in data['runs']:
        ident = run.get('plan_id')
        if not isinstance(ident,str) or not re.fullmatch('plan-[0-9a-f]{12}',ident):
            continue
        if ident not in kinds:
            try:
                record = read_json(root,f'{STATE}/plans/{ident}.json')
                kinds[ident] = record.get('evidence_kind') if record.get('plan_id') == ident else None
            except (OSError,ValueError):
                kinds[ident] = None
        if kinds[ident]:
            run['evidence_kind'] = kinds[ident]
    data['planningVersion'] = 5
    return data


def artifact(root, name):
    if name not in snapshot(root)['files']:
        raise ValueError('文件未登记或不存在')
    return inside(root, name)


def logs(root, run_id, channel):
    if not RUN_ID.fullmatch(run_id) or channel not in ('stdout', 'stderr'):
        raise ValueError('无效的实验或日志类型')
    path = inside(root, f'{STATE}/runs/{run_id}/{channel}.log')
    if not path.is_file():
        return {'text': '', 'truncated': False}
    with path.open('rb') as handle:
        offset = max(0, os.fstat(handle.fileno()).st_size - 65536)
        handle.seek(offset)
        return {'text': handle.read(65536).decode('utf-8', errors='replace'), 'truncated': offset > 0}


def command(root, args, origin=None, *, workspace=None):
    if not task(root):
        raise ValueError('请先在会话中启用论文复现任务')
    environment = None
    if origin:
        environment = dict(os.environ, PAPEREXEC_STUDIO_ORIGIN=origin, PAPEREXEC_REQUIRE_ORIGIN='1')
    if workspace and args[0] in ('approve-plan','task-plan'):
        environment = dict(os.environ,PAPEREXEC_EXECUTOR=workspace['environment'],
                           PAPEREXEC_SSH_TARGET=workspace.get('ssh_target') or '')
    result = subprocess.run([sys.executable, '-I', '-X', 'utf8', str(PLUGIN / 'scripts/paperexec.py'),
                             *args, '--workspace', str(root)], cwd=root, capture_output=True,
                            encoding='utf-8', errors='replace', timeout=25, env=environment)
    if result.returncode:
        raise ValueError(result.stderr[-1500:] or '插件操作失败')


def control_run(root, run_id, cancel, origin=None):
    if not RUN_ID.fullmatch(run_id):
        raise ValueError('无效的实验编号')
    base = f'{STATE}/runs/{run_id}'
    job = read_json(root, f'{base}/job.json')
    if job.get('run_id') != run_id or job.get('status') != 'running':
        raise ValueError('只能操作插件登记的未结算后台实验')
    if origin:
        workspace, session, turn = origin.split(':')
        if job.get('origin') != dict(source='studio', workspace_id=workspace, session_id=session, turn_id=turn):
            raise ValueError('实验不属于当前回合')
    for key, filename in [('exitcode_file', 'exitcode'), ('stdout', 'stdout.log'), ('stderr', 'stderr.log')]:
        expected = f'{base}/{filename}'
        if job.get(key) != expected or inside(root, expected) != root / expected:
            raise ValueError('作业路径与登记目录不匹配')
    status = job_status(root, base, job)
    if cancel and status != 'running':
        raise ValueError('实验已退出或进程身份无法确认，请刷新实验记录')
    if not cancel and status != 'pending':
        raise ValueError('实验尚未确认退出')
    command(root, ['attach', run_id, *(['--kill'] if cancel else [])], origin)
    return read_json(root, f'{base}/manifest.json')


def interruption_notice(row, selected):
    message = '本轮对话已停止。'
    if not row['workspace']:
        return message
    root = Path(row['workspace'])
    stopped, unconfirmed = [], []
    for ident in selected:
        try:
            result = control_run(root, ident, True, row['studio_origin'])
            (stopped if result.get('cancelled') else unconfirmed).append(ident)
        except (ValueError, OSError, subprocess.TimeoutExpired):
            unconfirmed.append(ident)
    if stopped:
        message += '已终止：' + '、'.join(stopped) + '。'
    if unconfirmed:
        message += '未确认终止：' + '、'.join(unconfirmed) + '，请查看实验记录。'
    try:
        runs = snapshot(root)['runs']
    except (OSError, ValueError, RuntimeError, KeyError, TypeError):
        return message + '暂时无法确认后台实验状态。'
    active = sum(run.get('status') == 'running' for run in runs if run.get('background'))
    if active:
        message += f'工作区仍有 {active} 个后台实验运行中。'
    if any(run.get('background') and run.get('status') == 'unknown' for run in runs):
        message += '有实验状态未知，请查看实验记录。'
    return message
