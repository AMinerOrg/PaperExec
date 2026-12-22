"""Resolve original goals independently of physical run and plan counts."""
import hashlib
import json
from pathlib import Path
import re


def successful(run, goal):
    completion = run.get('completion', {})
    if (run.get('returncode') != 0 or run.get('timed_out') or run.get('cancelled') or run.get('settings_invalid')
            or run.get('settings_mismatch') or not run.get('goal_validity', {}).get(goal, True)):
        return False
    return completion.get('status') == 'complete' or (completion.get('reason') == 'goal_outputs'
            and run.get('goal_validity', {}).get(goal) is True)


def summarize(root, claims, planned, runs, checks, fingerprint):
    latest = {}
    producers = {}
    for run in runs:
        if run.get('scope') != 'full' or not run.get('plan_id'):
            continue
        for goal in run.get('claim_ids', []):
            if planned.get(goal) == run['plan_id']:
                latest[goal] = run
        for item in run.get('artifacts', []):
            if isinstance(item, dict) and item.get('sha256'):
                producers.setdefault((item['path'], item['sha256']), []).append(run)
    digests = {}

    def digest(name):
        if name not in digests:
            try:
                path = root / name
                safe = path.is_relative_to(root) and path.resolve() == path and '..' not in Path(name).parts
                digests[name] = fingerprint(path) if safe and path.is_file() else None
            except (ValueError, OSError):
                digests[name] = None
        return digests[name]

    rows = {}
    for claim in claims:
        if claim.get('parent_claim'):
            continue
        goal = claim['id']
        run = latest.get(goal, {})
        required = goal in planned or claim.get('type') != 'qualitative' or bool(claim.get('metrics'))
        row = rows[goal] = dict(required=required, plan=planned.get(goal), run=run.get('run_id'),
                                produced=False, complete=False, checked=False, missing_metrics=[])
        relevant = [item for item in checks if item.get('claim_id') == goal]
        if not run:
            candidates = {}
            for check in relevant:
                if check.get('run_id') or check.get('plan_id') or goal in planned:
                    continue
                details = check.get('details', {})
                name = re.sub(r':\d+$', '', details.get('evidence') or details.get('path') or '')
                if not name or not any(path == name for path, _ in producers):
                    continue
                checksum = digest(name)
                matches = producers.get((name, checksum), [])
                if len(matches)==1 and successful(matches[0], goal) and goal not in matches[0].get('claim_ids', []):
                    candidates[matches[0]['run_id'],name] = dict(goal=goal, run=matches[0]['run_id'], path=name, sha256=checksum)
            if len(candidates)==1:
                row['candidate'] = next(iter(candidates.values()))
                row['produced'] = True
            continue
        output = run.get('goal_outputs', {}).get(goal)
        artifacts = {item['path']:item['sha256'] for item in run.get('artifacts', [])
                     if isinstance(item,dict) and item.get('sha256') and (not output or output['path']==item['path'])}
        row['produced'] = any(digest(name)==checksum for name,checksum in artifacts.items()) and run.get('goal_validity',{}).get(goal,True)
        intact = row['produced'] and all(digest(name)==checksum for name,checksum in artifacts.items())
        row['complete'] = intact and successful(run, goal)
        bound = {}
        for check in relevant:
            if check.get('run_id') != run['run_id'] or check.get('plan_id') != run['plan_id']:
                continue
            details = check.get('details', {})
            name = re.sub(r':\d+$', '', details.get('evidence') or details.get('path') or '')
            key = (check.get('metric') or (None if claim.get('metrics') else details.get('expected'))) if check.get('kind')=='number' else name
            valid = (check.get('passed') and check.get('tolerance_source')!='posthoc' and name in artifacts
                     and artifacts[name]==check.get('artifact_sha256')==digest(name)
                     and (check.get('kind')!='number' or details.get('evidence_precheck')=='verified'))
            bound[check.get('kind'),key] = check if valid else None
        metrics = claim.get('metrics', {})
        for name,expected in metrics.items():
            check = bound.get(('number',name), bound.get(('number',None)) if len(metrics)==1 else None)
            try:
                valid = check and float(expected)==check['details'].get('expected')
            except (TypeError,ValueError):
                valid = False
            if not valid:
                row['missing_metrics'].append(name)
        if any(item and item.get('workload_review') for item in bound.values()) and run.get('completion',{}).get('status')=='overrun':
            row['complete'] = intact and successful(dict(run,completion={'status':'complete'}), goal)
        numeric = claim.get('type') in ('scalar','range') or metrics
        row['checked'] = bool(row['complete'] and bound and all(bound.values()) and not row['missing_metrics']
                              and (not numeric or any(kind=='number' for kind, key in bound)))
    return rows


def association_id(task, candidate):
    return hashlib.sha256(json.dumps([task,candidate],sort_keys=True).encode()).hexdigest()
