from contextlib import contextmanager
import math
import os
import time

from .storage import config, lock, read_json, write_json


def limit():
    return int(os.getenv('PAPEREXEC_COMPUTE_SECONDS', '0'))


def summary(root, seconds):
    task = config(root)['task_id']
    used = 0.0
    reserved = 0.0
    pilot_used = 0.0
    active = []
    latest = None
    for path in sorted((root / '.reprostate/runs').glob('run-*/compute.json')):
        if path.resolve() != path:
            continue
        entry = read_json(path, {})
        if entry.get('task') != task:
            continue
        latest = path.parent.name
        if entry.get('scope') == 'pilot' or ('scope' not in entry and read_json(path.parent / 'execution-info.json', {}).get('scope') == 'pilot'):
            pilot_used += entry.get('elapsed', entry['cap'])
        if 'elapsed' in entry:
            used += entry['elapsed']
        else:
            duration = max(0, time.time() - entry['start'])
            used += min(entry['cap'], duration)
            if duration < entry['cap']:
                active.append(latest)
                reserved += entry['cap'] - duration
    left = max(0, seconds - used) if seconds else None
    return dict(limit=seconds, used=round(used, 3), remaining=left, active=active, latest=latest, reserved=reserved, pilot_used=pilot_used,
                exhausted=left is not None and left < 1, closing=left is not None and left <= min(120, seconds * .1))


def pilot_budget(root):
    seconds = limit()
    if not seconds:
        return dict(limit=None, remaining=None, cap=120)
    return pilot_allowance(summary(root,seconds))


def pilot_allowance(state):
    seconds = state['limit']
    allowance = max(1, math.floor(seconds * .15))
    left = max(0, min(allowance - state['pilot_used'], state['remaining'] - state['reserved']))
    return dict(limit=allowance, remaining=left, cap=min(300, max(1, seconds // 10), math.floor(left)))


def remaining(root):
    if limit():
        state = summary(root,limit())
        return max(0,state['remaining']-state['reserved'])
    return None


def availability(plan, state):
    if not state['limit'] or plan['status'] not in ('ready','needs_pilot'):
        return plan
    needed = max(1,plan.get('estimated_compute_seconds') or 0)
    if state['exhausted']:
        return dict(plan,status='blocked',reasons=['实验预算已用完，请汇总已有结果或增加总预算。'])
    if state['reserved'] and state['remaining']-state['reserved'] < needed:
        return dict(plan,status='waiting_reservation',reasons=['等待运行中的实验结算预算'],waiting_runs=state['active'])
    if plan.get('pilot_budget') and plan['status']=='needs_pilot':
        return dict(plan,pilot_budget=pilot_allowance(state))
    return plan


def execution_summary(root, history):
    state = summary(root,limit())
    state.update(runs=len(history),failed=sum(row.get('returncode') not in (None,0) for row in history),
                 duration_seconds=round(sum(row.get('duration_seconds') or 0 for row in history),3),
                 remote_seconds=round(sum((row.get('remote') or {}).get('elapsed') or 0 for row in history),3),by_scope={})
    for row in history:
        scope = row.get('scope') or 'other'
        state['by_scope'][scope] = state['by_scope'].get(scope,0)+1
    return state


def timing(seconds):
    if not seconds or not math.isfinite(seconds):
        return {}
    return {'REPRO_COMPUTE_SECONDS': str(math.floor(seconds)),
            'REPRO_SAVE_AFTER_SECONDS': str(math.floor(seconds-min(120,seconds*.1)))}


@contextmanager
def measure(directory, timeout):
    if not directory or not os.getenv('PAPEREXEC_METER'):
        yield timeout
        return
    root = directory.parents[2]
    with lock(root / '.reprostate/plugin/compute.lock', timeout=.2):
        left = remaining(root)
        cap = min(timeout or math.inf, left if left is not None else math.inf)
        scope = read_json(directory / 'execution-info.json', {}).get('scope')
        if scope == 'pilot':
            cap = min(cap, pilot_budget(root)['cap'])
            if cap < 1:
                raise ValueError('Pilot 校准额度已用完，请使用已有测量或明确标注的估算，不要重复试跑')
        if cap < 1:
            raise ValueError('实验预算已用完，请汇总已有结果或增加总预算')
        entry = dict(task=config(root)['task_id'], scope=scope, start=time.time(), cap=cap if math.isfinite(cap) else 604800)
        path = directory / 'compute.json'
        write_json(path, entry)
    start = time.monotonic()
    schedule = timing(cap)
    previous = {key:os.getenv(key) for key in schedule}
    os.environ.update(schedule)
    try:
        yield cap if math.isfinite(cap) else 0
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key,None)
            else:
                os.environ[key] = value
        entry['elapsed'] = min(entry['cap'], time.monotonic() - start)
        write_json(path, entry)
