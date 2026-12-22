import json
import math
import os
from pathlib import Path
import subprocess
import sys

from . import compute, executor
from .features import digest
from .storage import config, lock, read_json, relative_output, write_json


def compare(selected, count, rate, other_rate, setup, other_setup, transfer):
    if not all(math.isfinite(value) and value > 0 for value in (rate,other_rate)):
        raise ValueError('Both executors need a positive comparable rate')
    alternate = 'local' if selected == 'opensandbox' else 'opensandbox'
    times = {selected:setup+count/rate,alternate:other_setup+count/other_rate}
    times['opensandbox'] += transfer
    return dict(seconds={name:math.ceil(value) for name,value in times.items()},
                suggested=min(times,key=times.get), selected=selected, transfer_seconds=transfer)


def preview(root, filename):
    from .planning import load_plan, enforce_settings
    from paperexec.cli import _redact_command
    source = root/relative_output(root,filename)
    if source.resolve() != source or source.stat().st_size > 65536:
        raise ValueError('Expected a small local schedule file')
    jobs = read_json(source)
    if not isinstance(jobs,dict) or set(jobs) != {'local','opensandbox'}:
        raise ValueError('Schedule needs independent local and opensandbox jobs')
    rows = []
    paths = set()
    for target in ('opensandbox','local'):
        job = jobs[target]
        if not isinstance(job,dict) or set(job)-{'plan','command','artifacts','timeout','upload','material'}:
            raise ValueError('Invalid schedule fields')
        command = job.get('command')
        artifacts = job.get('artifacts')
        timeout = job.get('timeout')
        if (not isinstance(job.get('plan'),str) or not command or not artifacts or type(timeout) != int or not 1<=timeout<=86400
                or not all(isinstance(group,list) and all(isinstance(value,str) and value for value in group)
                           for group in (command,artifacts,job.get('upload',[]),job.get('material',[])))
                or command != _redact_command(command)):
            raise ValueError('Use explicit plans, plain argument lists, new artifacts and bounded timeouts')
        plan = load_plan(root,job['plan'])
        enforce_settings(plan)
        if (plan['executor'] != target or plan['status'] != 'ready' or plan.get('block_size')
                or (plan.get('estimated_compute_seconds') or 0)>timeout):
            raise ValueError('Use two ready independent fixed plans with sufficient time')
        if target=='local' and (job.get('upload') or job.get('material')):
            raise ValueError('Remote inputs are only for the remote job')
        for value in artifacts:
            path = root/relative_output(root,value)
            if path in paths or path.exists() or path.resolve()!=path:
                raise ValueError('Outputs must be new and disjoint')
            paths.add(path)
        inputs = executor.upload_manifest(root,job.get('upload',[]))
        rows.append(dict(job=job,executor=target,claim=plan['claim'],claims=plan.get('claim_ids') or [plan['claim']],plan_digest=digest(plan),inputs=inputs))
    total = sum(row['job']['timeout'] for row in rows)
    left = compute.remaining(root)
    if left is not None and total>left:
        raise ValueError('Combined reservations exceed the task compute allowance')
    return dict(jobs=rows,reserved_seconds=total,digest=digest([config(root)['task_id'],executor.DOMAIN,rows]))


def launch(root,row):
    job = row['job']
    argv = [sys.executable,'-I','-X','utf8',str(Path(__file__).resolve().parents[2]/'scripts/paperexec.py'),
            'run','--background','--executor',row['executor'],'--plan',job['plan'],
            *(token for goal in row['claims'] for token in ('--claim',goal)),
            '--timeout',str(job['timeout'])]
    for key,flag in [('artifacts','--artifact'),('upload','--upload'),('material','--material')]:
        for path in job.get(key,[]):
            argv += [flag,path]
    env = dict(os.environ,PAPEREXEC_UPLOAD_MANIFEST=json.dumps(row['inputs']),PAPEREXEC_PLAN_DIGEST=row['plan_digest'])
    result = subprocess.run([*argv,'--',*job['command']],cwd=root,env=env,capture_output=True,encoding='utf8',timeout=30)
    if result.returncode:
        raise ValueError('Launch refused; inspect registered jobs before retrying: '+result.stderr[:500])
    return json.loads(result.stdout)['run_id']


def schedule(args):
    if os.getenv('PAPEREXEC_STUDIO_ORIGIN') or os.getenv('PAPEREXEC_EXECUTOR') or os.getenv('PAPEREXEC_PLUGIN_HOST_PHASE'):
        raise ValueError('Mixed execution requires an independent owner CLI, not a single-environment session')
    root = Path(args.workspace).resolve()
    folder = root/'.reprostate/plugin/schedules'
    with lock(folder/'dispatch.lock'):
        result = preview(root,args.file)
        if args.confirm:
            if result['digest'] != args.confirm:
                raise ValueError('Schedule or inputs changed; preview again')
            path = folder/(result['digest']+'.json')
            if path.exists():
                raise ValueError('Already dispatched; inspect the schedule and jobs instead of replaying')
            result['started'] = {}
            write_json(path,result)
            for row in result['jobs']:
                result['started'][row['executor']] = launch(root,row)
                write_json(path,result)
        print(json.dumps(result,ensure_ascii=False))
    return 0
