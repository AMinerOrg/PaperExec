"""Read a task without mutations and archive evidence at explicit runtime milestones."""
import hashlib
import json
from pathlib import Path
import re
import shutil
import sys
import time

from . import downloads, executor, material_groups, portfolio, task_environment
from .stages import FINAL, REPORTS, markdown, report_key, workflow
from .phases import allocation
from .storage import TASK_SCHEMA, write_json
if '.' in (__package__ or ''):
    from ..paperexec import goal_coverage
    from ..paperexec.job_worker import process_identity
    from ..paperexec.portable import pid_alive
else:
    from paperexec import goal_coverage
    from paperexec.job_worker import process_identity
    from paperexec.portable import pid_alive


STATE = '.reprostate'
RUN_ID = re.compile(r'run-\d+')


def job_status(root, base, job):
    if inside(root, f'{base}/exitcode').is_file():
        return 'pending'
    pid = job.get('pid')
    identity = job.get('process_identity')
    if (job.get('status') == 'running' and isinstance(pid, int) and 0 < pid < 2**31
            and identity and pid_alive(pid) and process_identity(pid) == identity):
        return 'running'
    return 'unknown'


def inside(root, name):
    relative = Path(name)
    if relative.anchor or '..' in relative.parts or any(':' in part for part in relative.parts):
        raise ValueError('文件路径必须位于工作区内')
    target = (root / relative).resolve()
    if not target.is_relative_to(root) or target == root:
        raise ValueError('文件位于工作区之外')
    return target


def read_json(root, name):
    path = inside(root, name)
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict):
        raise ValueError(f'{name} 格式错误')
    return data


def records(root, name):
    path = inside(root, f'{STATE}/{name}.jsonl')
    rows = []
    if path.is_file():
        with path.open(encoding='utf-8') as handle:
            for line in handle:
                if not line.strip():
                    continue
                try:
                    row = json.loads(line, parse_constant=lambda value: None)
                except json.JSONDecodeError:
                    if not line.endswith('\n'):
                        break
                    raise
                if isinstance(row, dict):
                    rows.append(row)
    return rows


def task(root):
    if not root.is_dir():
        raise ValueError('找不到工作区，请检查目录是否已移动')
    state = inside(root, STATE)
    if not state.exists():
        return {}
    cfg = read_json(root, f'{STATE}/plugin/task.json')
    if cfg.get('schema') != TASK_SCHEMA or not cfg.get('task_id'):
        raise ValueError('已有 .reprostate 不属于 PaperExec，不能自动接管')
    if cfg.get('root') != str(root):
        raise ValueError('任务目录已变更，请先在 CLI 确认并执行 resume --relocate')
    return cfg


def selected_files(root, relative, entries, include):
    members = []
    for entry in entries[:100]:
        if not isinstance(entry, dict) or not isinstance(entry.get('path'), str) or type(entry.get('size')) is not int:
            continue
        member = Path(entry['path'])
        if member.anchor or not member.parts or any(part.startswith('.') or ':' in part for part in member.parts):
            continue
        name = (relative / member).as_posix()
        row = dict(path=name, label=member.as_posix(), size=entry['size'], status='missing')
        try:
            path = inside(root, name)
            if path == root / name and path.is_file():
                row.update(preview=name, status='ready' if path.stat().st_size == entry['size'] else 'changed')
                include(name)
        except (OSError, ValueError, RuntimeError):
            pass
        members.append(row)
    return members


def material_inventory(root, include, task_id=None, groups=None):
    manifest = 'materials/manifest.json'
    try:
        path = inside(root, manifest)
        if path != root / manifest or not path.is_file() or path.stat().st_size > 4 * 1024 * 1024:
            return []
        data = read_json(root, manifest)
    except (ValueError, OSError, RuntimeError):
        return []
    if data.get('schema') != 'paperexec.materials.v1' or not isinstance(data.get('items'), list):
        return []
    include(manifest)
    if groups is not None and isinstance(data.get('groups'),list):
        groups.extend(data['groups'])
    rows = []
    for item in data['items'][:1000]:
        if not isinstance(item, dict) or not isinstance(item.get('path'), str):
            continue
        relative = Path(item['path'])
        if not relative.parts or any(part.startswith('.') for part in relative.parts):
            continue
        try:
            target = inside(root, relative)
            if target != root / relative:
                continue
            row = {key: item[key] for key in ('kind', 'version', 'source', 'status', 'error', 'failure_code', 'checked_at', 'location')
                   if isinstance(item.get(key), str)}
            row['path'] = relative.as_posix()
            row['directory'] = item.get('directory') is True
            row['required'] = item.get('required') is True
            row['cache_hit'] = item.get('cache_hit') is True
            row['size'] = item.get('size') if isinstance(item.get('size'), int) else 0
            review = downloads.preview(item, task_id)
            remote = row.get('location') == 'remote'
            route = item.get('route') or {}
            row['route'] = {key: route[key] for key in ('local_seconds','remote_seconds','upload_basis') if key in route}
            if review:
                row['review'] = dict(review, free=route.get('remote_free',0) if remote else shutil.disk_usage(root).free)
            elif remote and row.get('status') == 'ready':
                lease = executor.read_json(executor.lease_path(root),{}) if task_id else {}
                if (not lease.get('id') or item.get('instance_tag') != executor.instance_tag(lease['id'])
                        or lease.get('expires',0) <= time.time()):
                    row.update(status='missing', expired=True)
            elif row.get('status') != 'failed':
                if item.get('directory') and target.is_dir():
                    if item.get('partial') and isinstance(item.get('files'), list):
                        members = selected_files(root, relative, item['files'], include)
                        row.update(partial=True, members=members)
                        if len(members) != len(item['files']) or any(member['status'] != 'ready' for member in members):
                            row['status'] = 'changed'
                    for filename in ('README.md', 'README.rst', 'README.txt', 'README'):
                        document = target / filename
                        if document.is_file() and document.resolve() == document:
                            row['preview'] = document.relative_to(root).as_posix()
                            break
                elif not item.get('directory') and target.is_file():
                    row['preview'] = row['path']
                    if target.stat().st_size != row['size']:
                        row['status'] = 'changed'
                else:
                    row['status'] = 'missing'
            include(row.get('preview'))
            rows.append(row)
        except (OSError, ValueError, RuntimeError):
            continue
    return rows


def display_materials(inventory, plans, groups=None):
    return material_groups.project(inventory, groups, plans)


def snapshot(root, native_id=None, *, fingerprint=executor.fingerprint):
    cfg = task(root)
    contract = read_json(root, f'{STATE}/contract.json')
    state = read_json(root, f'{STATE}/state.json')
    block = read_json(root, f'{STATE}/blocked.json')
    binding = {}
    if cfg and native_id:
        digest = hashlib.sha256(('claude-code\0' + native_id).encode()).hexdigest()
        marker = read_json(root, f'{STATE}/plugin/sessions/{digest}.json')
        if marker.get('task_id') == cfg['task_id'] and marker.get('active'):
            binding = {'pushes': marker.get('push_count', 0)}

    claims = records(root, 'claims')
    checks = records(root, 'verification')
    mappings = records(root, 'mappings')
    runs = {row['run_id']: row for row in records(root, 'runs') if RUN_ID.fullmatch(str(row.get('run_id')))}
    folder = inside(root, f'{STATE}/runs')
    for entry in folder.glob('run-*'):
        ident = entry.name
        if not RUN_ID.fullmatch(ident) or ident in runs:
            continue
        base = f'{STATE}/runs/{ident}'
        manifest = read_json(root, f'{base}/manifest.json')
        if manifest:
            runs[ident] = manifest
            continue
        job = read_json(root, f'{base}/job.json')
        if job or inside(root, f'{base}/stdout.log').exists():
            info = read_json(root, f'{base}/execution-info.json')
            foreground = dict(pid=info.get('foreground_pid'), process_identity=info.get('foreground_identity'), status='running')
            runs[ident] = {**job, **info, 'run_id': ident, 'background': bool(job),
                           'started_at': job.get('started_at') or info.get('foreground_start'),
                           'status': job_status(root, base, job or foreground)}
            runs[ident]['allocation'] = allocation(entry, runs[ident])

    for ident, run in runs.items():
        if run.get('executor') in ('opensandbox','ssh'):
            run['remote'] = read_json(root, f'{STATE}/runs/{ident}/remote.json') or run.get('remote', {})
    files = {}

    def include(name):
        if not isinstance(name, str) or not name:
            return
        relative = Path(name)
        if any(part.startswith('.') for part in relative.parts):
            return
        try:
            path = inside(root, name)
            if path.is_file() and not any(part.startswith('.') for part in path.relative_to(root).parts):
                files[relative.as_posix()] = path.stat().st_size
        except (OSError, ValueError):
            return

    for name in [*contract.get('required_outputs', []), *contract.get('authoritative_documents', []),
                 FINAL, 'reproduction-report.en.md', 'reproduction-report.zh.md', 'outputs.json']:
        include(name)
    reports = root / 'reports'
    if reports.is_dir() and reports.resolve() == reports:
        for path in sorted(reports.glob('*.md')):
            name = path.relative_to(root).as_posix()
            if report_key(name) and not path.is_symlink():
                include(name)
    for check in checks:
        details = check.get('details', {})
        include(re.sub(r':\d+$', '', details.get('evidence') or details.get('path') or ''))
    for run in runs.values():
        for name in run.get('remote',{}).get('partial',{}):
            include(name)
        for item in run.get('artifacts', []):
            include(item.get('path') if isinstance(item, dict) else item)
    for path in root.glob('*.pdf'):
        include(path.name)
    for path in inside(root, 'outputs').glob('*'):
        include(path.relative_to(root).as_posix())

    groups = []
    inventory = material_inventory(root, include, cfg.get('task_id'), groups)
    preparation = read_json(root, f'{STATE}/plugin/preparation.json')
    for run in runs.values():
        scope = run.get('scope')
        run['activity'] = (scope if scope in ('pilot', 'repair', 'setup', 'probe', 'explore') else
                           'experiment' if run.get('claim_ids') else 'unclassified')
    experiments = [run for run in runs.values() if run['activity'] == 'experiment']
    outputs = contract.get('required_outputs') or [FINAL]
    phases = {'任务定义': bool(claims or contract.get('status') == 'ready'), '代码映射': bool(mappings),
              '实验正常退出': any(run.get('returncode') == 0 and not run.get('timed_out') and not run.get('cancelled') for run in experiments),
              '核查已记录': bool(checks), '交付文件齐备': all(files.get(name) for name in outputs)}
    data = {'taskId': cfg.get('task_id'), 'enabled': cfg.get('enabled'), 'binding': binding,
            'preparation': preparation.get('activities', []) if preparation.get('task') == cfg.get('task_id') else [],
            'contract': contract, 'phases': phases, 'blocked': block.get('reason') or state.get('blocked_reason'),
            'claims': claims, 'mappings': mappings, 'checks': checks, 'files': files,
            'runs': [runs[key] for key in sorted(runs, key=lambda key: int(key[4:]), reverse=True)]}
    diagnoses = read_json(root, f'{STATE}/plugin/diagnoses.json')
    if block.get('reason'):
        data['blockedClaims'] = block.get('claims',[]) if block.get('scope') == 'experiment' else []
        data['blockDigest'] = hashlib.sha256(json.dumps(block,sort_keys=True).encode()).hexdigest()
    elif preparation.get('waiting') and preparation.get('task') == cfg.get('task_id'):
        data['waiting'] = preparation['waiting']
    plans = []
    approvals = read_json(root, f'{STATE}/plans/approvals.json')
    current = read_json(root, f'{STATE}/plans/current.json')
    for claim, ident in current.items():
        if not isinstance(ident, str) or not re.fullmatch('plan-[0-9a-f]{12}', ident):
            continue
        document = inside(root, f'{STATE}/plans/{ident}.json')
        if not document.is_file():
            continue
        raw_plan = document.read_bytes()
        plan = json.loads(raw_plan)
        if (not isinstance(plan, dict) or plan.get('plan_id') != ident or plan.get('claim') != claim
                or any(current.get(goal)!=ident for goal in portfolio.goals(plan))):
            continue
        approval = approvals.get(ident) or read_json(root, f'{STATE}/plans/{ident}.approval.json')
        plan['preview_sha256'] = hashlib.sha256(raw_plan).hexdigest()
        portfolio.apply_decision(plan, approval, plan['preview_sha256'])
        plans.append(plan)
    data['plans'] = sorted(plans, key=lambda plan: plan.get('created_at', 0), reverse=True)
    data['preflight'] = read_json(root, f'{STATE}/plans/preflight.json') or None
    routes = {goal:plan for plan in plans for goal in portfolio.goals(plan)}
    for plan in plans:
        if plan.get('depends_on'):
            plan['waiting_for'] = portfolio.prerequisites(plan, routes, data['runs'])
    preview = data['preflight']
    if preview and preview.get('created_at',0) >= routes.get(preview.get('claim'),{}).get('created_at',0):
        routes[preview.get('claim')] = preview
    data['materials'], data['attempts'] = display_materials(inventory, routes.values(), groups)
    data['reportTimes'] = {name:inside(root,name).stat().st_mtime for name in [FINAL,*outputs] if files.get(name) and name.endswith('.md')}
    data['environments'] = {}
    targets = {row.get('executor') for row in routes.values()} & {'local','opensandbox','ssh'}
    destinations = {plan.get('ssh_target') for plan in routes.values() if plan.get('executor')=='ssh'}
    if not routes:
        latest_setup = next((run for run in data['runs'] if run.get('scope')=='setup'),{})
        if latest_setup.get('executor')=='ssh':
            targets.add('ssh')
            destinations.add(latest_setup.get('ssh_target'))
    for target in targets:
        try:
            if target=='ssh' and (len(destinations)!=1 or None in destinations):
                data['environments'][target] = 'unknown'
                continue
            state = task_environment.binding(root,target,history=data['runs'][::-1],
                                             ssh_target=next(iter(destinations)) if target=='ssh' else None)
            data['environments'][target] = state['status']
            if target=='ssh' and state.get('read_only') and state['status']=='ready':
                for run in data['runs']:
                    if run.get('environment_snapshot')==state['snapshot'] and run.get('ssh_target')==state['instance_tag']:
                        run['reused_python'] = state['python_path']
                        break
        except (OSError,ValueError,KeyError):
            data['environments'][target] = 'unknown'
    data['downloadRequests'] = [item for item in inventory if item.get('review')]
    data['portfolio'] = portfolio.summarize(plans, data['runs'])
    data['coverage'] = goal_coverage.summarize(root, claims, current, reversed(data['runs']), checks, fingerprint)
    associations = read_json(root, f'{STATE}/plugin/output-associations.json')
    for row in data['coverage'].values():
        if row.get('candidate'):
            key = goal_coverage.association_id(cfg.get('task_id'), row['candidate'])
            row.update(review_id=key, associated=key in associations)
    data['workflow'] = workflow(data, diagnoses, block)
    defined = claims or any(contract.get(field) for field in ('objective', 'success_conditions', 'constraints', 'authoritative_documents'))
    available = {'contract': defined, 'map': mappings or plans or inventory or experiments, 'experiment': experiments, 'verify': checks}
    for stage in data['workflow']['stages']:
        if cfg and available.get(stage['key']):
            content = markdown(cfg['task_id'], stage).encode('utf-8')
            stage['digest'] = hashlib.sha256(content).hexdigest()
            for path in archive_paths(root,stage):
                name = path.relative_to(root).as_posix()
                if name in stage['archives'] and files[name]==len(content) and path.read_bytes()==content:
                    stage['currentArchive'] = name
                    break
    final = data['workflow']['finalReport']
    if final:
        report = inside(root,final).stat()
        record = read_json(root, f'{STATE}/plugin/report.json')
        identity = [final,report.st_size,report.st_mtime_ns]
        inputs = {stage['key']:stage.get('digest') for stage in data['workflow']['stages'] if stage['key'] in ('contract','experiment','verify')}
        package = data['workflow']['stages'][-1]
        if record.get('identity')==identity and record.get('inputs')!=inputs:
            package['status']='待更新'
        data['reportRecord'] = dict(identity=identity,inputs=inputs,kind=package['status'])
    return data


def archive_stage(root, key, digest):
    if key not in REPORTS:
        raise ValueError('仅可保存前四个阶段的证据摘要')
    data = snapshot(root)
    stage = next(item for item in data['workflow']['stages'] if item['key'] == key)
    if not stage.get('digest') or stage['digest'] != digest:
        raise ValueError('阶段暂无记录或证据已更新，请刷新后重新预览')
    return save_stage(root,data,stage)


def archive_paths(root, stage):
    target = root / REPORTS[stage['key']]
    return target, target.with_suffix(f".{stage['digest'][:12]}.md")


def save_stage(root, data, stage):
    content = markdown(data['taskId'], stage).encode('utf-8')
    folder = root / 'reports'
    if folder.is_symlink() or folder.resolve() != folder:
        raise ValueError('报告目录不能是链接')
    folder.mkdir(exist_ok=True)
    reserved = {root / name for name in data['contract'].get('required_outputs',[])}
    for path in archive_paths(root,stage):
        if path in reserved:
            continue
        if path.is_symlink() or path.resolve() != path:
            raise ValueError('报告路径不能是链接')
        try:
            with path.open('xb') as handle:
                handle.write(content)
        except FileExistsError:
            if not path.is_file() or path.stat().st_size != len(content) or path.read_bytes() != content:
                continue
        return {'path': path.relative_to(root).as_posix()}
    raise ValueError('归档路径已被其他文件占用，未覆盖原文件')


def archive_milestone(root, action):
    milestones = {'claim':('contract',), 'contract':('contract',), 'map':('map',), 'plan':('map',),
                  'approve-plan':('map',), 'verify-file':('verify',), 'verify-number':('verify',)}
    if action in ('run','attach','wait','repair'):
        keys = ('map','experiment')
    elif action in ('block','pause','handoff','interrupted','deliver','check'):
        keys = tuple(REPORTS)
    elif action in milestones:
        keys = milestones[action]
    else:
        return
    try:
        data = snapshot(root)
        for stage in data['workflow']['stages']:
            if stage['key'] not in keys or not stage.get('digest') or stage.get('currentArchive'):
                continue
            if action in ('claim','contract') and stage['status']!='已完成':
                continue
            if stage['key']=='experiment' and stage['status']=='进行中' and action not in ('interrupted','pause','block','handoff'):
                continue
            try:
                save_stage(root,data,stage)
            except (OSError,ValueError) as exc:
                print(json.dumps({'stage_archive_error':str(exc),'stage':stage['key']}),file=sys.stderr)
        record = data.get('reportRecord')
        if record and action in ('check','deliver','handoff','interrupted','block','pause'):
            path = root / STATE / 'plugin/report.json'
            if path.resolve()==path and read_json(root,f'{STATE}/plugin/report.json').get('identity')!=record['identity']:
                write_json(path,record)
    except (OSError,ValueError,RuntimeError,TypeError,KeyError) as exc:
        print(json.dumps({'stage_archive_error':str(exc)}), file=sys.stderr)
