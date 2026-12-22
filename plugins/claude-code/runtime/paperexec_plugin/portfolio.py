"""Read-only task summary shared by the Studio preview and CLI approval gate."""
import hashlib
import json
import math
import time


def goals(plan):
    return plan.get('claim_ids') or [plan['claim']]


def apply_decision(plan, decision, checksum):
    if plan['status'] != 'needs_approval' or decision.get('sha256') != checksum:
        return
    if decision.get('approved') is True:
        plan.update(status='ready', approved=True)
        if decision.get('fixed_blocks') and plan.get('block_size'):
            plan.update(fixed_blocks=True, minimum=plan['planned_samples'], adaptive_max=plan['planned_samples'])
    elif decision.get('approved') is False:
        reason = '已保留全量要求。' if plan.get('full_fallback') else '已停止本次方案。'
        plan.update(status='blocked', declined=True, reasons=[reason + '请调整目标、预算或执行环境后重新规划。'])


def completed(run):
    return (run.get('returncode') == 0 and not run.get('timed_out') and not run.get('cancelled')
            and run.get('completion', {}).get('status') == 'complete'
            and not run.get('settings_mismatch') and not run.get('settings_invalid'))


def prerequisites(plan, routes, runs, root=None):
    waiting = []
    for goal in plan.get('depends_on', []):
        route = routes.get(goal, {})
        matches = [row for row in runs if row.get('plan_id') and row['plan_id'] == route.get('plan_id')]
        latest = max(matches, key=lambda row:(len(row['run_id']), row['run_id']), default={})
        if route.get('status') != 'ready' or not completed(latest) or not latest.get('artifacts'):
            waiting.append(goal)
        elif root:
            from .executor import fingerprint
            from .storage import relative_output
            for item in latest['artifacts']:
                path = root / relative_output(root, item['path'])
                if not item.get('sha256') or not path.is_file() or path.resolve()!=path or fingerprint(path)!=item['sha256']:
                    waiting.append(goal)
                    break
    return waiting


def pending_seconds(plans, runs):
    latest = {run.get('plan_id'): run for run in runs}
    return sum(plan.get('estimated_compute_seconds') or 0 for plan in plans
               if plan['status'] == 'ready' and not completed(latest.get(plan['plan_id'], {})))


def summarize(plans, runs):
    latest = {}
    for run in sorted(runs, key=lambda item: (len(item['run_id']), item['run_id']), reverse=True):
        latest.setdefault(run.get('plan_id'), run)
    pending = []
    fallbacks = []
    rows = []
    seconds = download = reserve = 0
    unknown = False
    issues = []
    waiting = []
    deadlines = []
    caps = []
    compute_left = []
    compute_total = 0
    for plan in sorted(plans, key=lambda item: item['plan_id']):
        ident = plan['plan_id']
        run = latest.get(ident, {})
        done = completed(run)
        rows.append([ident, plan['preview_sha256'], plan['status'], done])
        if done:
            continue
        if plan['status'] == 'needs_approval':
            pending.append(ident)
            if plan.get('full_fallback'):
                fallbacks.append(f"{plan['claim']}：{plan['planned_samples']}/{plan['samples']} 条")
        elif plan['status'] == 'needs_download':
            issues.append(plan['claim'] + ' 等待材料确认与重新规划')
        elif plan['status'] == 'needs_pilot':
            waiting.append(plan['claim'])
        elif plan['status'] != 'ready':
            issues.append(plan['claim'] + ' 尚需试运行或重新规划')
        if plan.get('deadline'):
            deadlines.append(plan['deadline'])
        caps.append(plan['download_left_mb'])
        if plan.get('compute_remaining') is not None:
            compute_left.append(plan['compute_remaining'])
        compute_total += plan.get('estimated_compute_seconds') or 0
        unknown |= plan.get('estimated_compute_seconds') is None
        seconds += sum(plan.get(name) or 0 for name in ('estimated_compute_seconds', 'estimated_download_seconds', 'setup_seconds'))
        reserve = max(reserve, plan.get('reserve_seconds', 0))
        download += math.ceil((plan.get('download_mb') or 0) * (plan['planned_samples'] / plan['samples'] if plan.get('sharded') else 1))
    if compute_left and compute_total > min(compute_left):
        issues.append('预计计算量超出剩余实验预算')
    if deadlines and time.time() + seconds + reserve > min(deadlines):
        issues.append('预计超出交付时限，请调整计划')
    if unknown and (compute_left or deadlines) and not waiting:
        waiting.append('estimate')
    if caps and download > min(caps):
        issues.append('合计下载量超过剩余额度，请核对共享材料并重新规划')
    return dict(digest=hashlib.sha256(json.dumps(rows).encode()).hexdigest(), pending=pending, waiting=waiting, issues=issues, fallbacks=fallbacks,
                seconds=None if unknown else seconds + reserve, download_mb=download, reserve_seconds=reserve)
