"""Bounded, explicit sample accounting and comparable-run timing estimates."""
import json
import math
import statistics
import time

from . import executor, experiment_settings, phases
from .features import digest, inputs, records
from .storage import relative_output


def tracking(root, args):
    predictions = relative_output(root, args.predictions) if args.predictions else None
    if predictions and predictions not in args.artifact:
        raise ValueError('--predictions must refer to a declared --artifact')
    previous = {}
    for name in args.artifact:
        path = root / name
        if path.is_file():
            stat = path.stat()
            previous[name] = [stat.st_size, stat.st_mtime_ns]
    return dict(predictions=predictions, previous=previous, started=time.time())


def counts(value, planned):
    valid = value.get('valid_samples')
    failed = value.get('failed_samples', 0)
    skipped = value.get('skipped_samples', 0)
    if any(type(number) is not int or not 0 <= number <= 10**12 for number in (valid, failed, skipped)):
        raise ValueError('Invalid sample count')
    processed = value.get('processed_samples', valid + failed + skipped)
    if (type(processed) is not int or processed != valid + failed + skipped or type(value.get('planned_samples', planned)) is not int
            or value.get('planned_samples', planned) != planned):
        raise ValueError('Inconsistent sample counts')
    return dict(processed=processed, valid=valid, failed=failed, skipped=skipped)


def predictions(path):
    seen = set()
    totals = {'valid': 0, 'failed': 0, 'skipped': 0}
    with path.open(encoding='utf-8') as stream:
        for line in stream:
            row = json.loads(line)
            if not isinstance(row, dict):
                raise ValueError('Expected prediction object')
            ident = row.get('sample_id')
            status = row.get('status', 'valid')
            if (type(ident) not in (int, str) or ident == '' or str(ident) in seen or len(seen) >= 500000
                    or not isinstance(status, str) or status not in totals
                    or (status == 'valid' and row.get('prediction') is None)):
                raise ValueError('Duplicate or invalid prediction')
            seen.add(str(ident))
            totals[status] += 1
    return dict(processed=len(seen), **totals)


def assess_outputs(root, run):
    outputs = run.get('goal_outputs', {})
    validity = dict.fromkeys(outputs, False)
    previous = run.get('sample_tracking', {}).get('previous', {})
    for item in run['artifacts']:
        name = item['path']
        matches = {goal:entry for goal,entry in outputs.items() if entry['path']==name}
        if not matches and not name.lower().endswith('.json'):
            continue
        if not item.get('sha256') or not item.get('size_bytes'):
            continue
        try:
            path = root / relative_output(root, name)
            if path.resolve()!=path or previous.get(name)==[item['size_bytes'],path.stat().st_mtime_ns]:
                continue
            if not matches and item['size_bytes']>2*1024**2:
                continue
            if executor.fingerprint(path)!=item['sha256']:
                continue
            value = None
            if name.lower().endswith('.json') and item['size_bytes']<=2*1024**2:
                value = json.loads(path.read_bytes())
            if isinstance(value,dict) and 'experiment_result' in value:
                counts = value['experiment_result']
                if (not isinstance(counts,dict) or any(type(counts.get(key))!=int or counts[key]<0 for key in ('attempted','succeeded','failed'))
                        or counts['attempted']!=counts['succeeded']+counts['failed'] or not counts['succeeded']):
                    run['result_error'] = dict(reason='no_valid_results',path=name)
                elif counts['failed'] and not run.get('result_error'):
                    run['result_error'] = dict(reason='partial_results',path=name)
            for goal, entry in matches.items():
                key = entry.get('key')
                validity[goal] = not key or (isinstance(value,dict) and type(value.get(key)) in (int,float) and math.isfinite(value[key]))
        except (OSError, ValueError, RecursionError, OverflowError):
            continue
    if outputs:
        run['goal_validity'] = validity


def measure(root, run):
    result = measure_samples(root, run)
    validity = run.get('goal_validity', {})
    if validity and not all(validity.values()) and (result['status']=='complete' or (
            result.get('source')=='artifacts' and set(result['files']) | {entry['path'] for entry in run['goal_outputs'].values()}
            >= {item['path'] for item in run['artifacts']})):
        result.update(status='partial' if any(validity.values()) else 'invalid',reason='goal_outputs')
    return result


def measure_samples(root, run):
    phases.settle(root, run)
    options = run['sample_tracking']
    planned = run['planned_samples']
    fixed = run.get('work_unit') == 'fixed'
    fresh = set()
    found = []
    try:
        for item in run['artifacts']:
            name = item['path']
            if fixed and item.get('size_bytes') and item.get('sha256'):
                path = root / relative_output(root, name)
                if options['previous'].get(name) != [item['size_bytes'],path.stat().st_mtime_ns] and executor.fingerprint(path)==item['sha256']:
                    fresh.add(name)
            rows = name == options['predictions']
            if not rows and not name.lower().endswith('.json'):
                continue
            path = root / relative_output(root, name)
            if not item.get('sha256') or item['size_bytes'] > (32 if rows else 2) * 1024**2:
                continue
            if options['previous'].get(name) == [item['size_bytes'], path.stat().st_mtime_ns]:
                continue
            if rows:
                found.insert(0, ('predictions', name, predictions(path)))
            else:
                try:
                    value = json.loads(path.read_bytes())
                except (ValueError, RecursionError):
                    continue
                if isinstance(value, dict):
                    for source in (value, value.get('metadata')):
                        if isinstance(source, dict) and 'actual_settings' in source:
                            try:
                                experiment_settings.observe(run,source['actual_settings'],name)
                            except ValueError:
                                run['settings_invalid'] = True
                if not fixed and isinstance(value, dict) and 'valid_samples' in value:
                    if run.get('mve_metrics'):
                        missing = [key for key in run['mve_metrics'] if type(value.get(key)) not in (int,float) or not math.isfinite(value[key])]
                        if missing or executor.fingerprint(path)!=item['sha256']:
                            return dict(status='invalid',reason='mve_metrics',missing=missing)
                    if run.get('primary_samples') and any(type(value.get(key))!=int or value[key]!=run[key]
                                                           for key in ('primary_samples','auxiliary_samples')):
                        return dict(status='conflict',reason='workload_breakdown')
                    found.append(('summary', name, counts(value, planned)))
        if (run.get('mve_metrics') or run.get('primary_samples')) and not any(entry[0]=='summary' for entry in found):
            return dict(status='invalid',reason='missing_summary')
        if fixed:
            complete = bool(fresh) and len(fresh)==len(run['artifacts']) and not (run['returncode'] or run['timed_out'] or run['cancelled'])
            return dict(status='complete' if complete else 'invalid', source='artifacts', files=sorted(fresh))
        if options['predictions'] and not any(entry[0] == 'predictions' for entry in found):
            return {'status': 'invalid'}
        with (root / run['stdout']).open('rb') as stream:
            stream.seek(max(0, stream.seek(0, 2) - 65536))
            for line in stream:
                if line.startswith(b'PAPEREXEC_COUNTS '):
                    value = json.loads(line.split(maxsplit=1)[1])
                    if not isinstance(value, dict):
                        raise ValueError('Expected count object')
                    found.append(('log', run['stdout'], counts(value, planned)))
        if not found:
            return {'status': 'unknown'}
        source, path, result = found[0]
        if any(entry[2] != result for entry in found):
            return {'status': 'conflict'}
        status = 'overrun' if result['processed'] > planned else 'complete' if result['valid'] == planned else 'partial'
        if run.get('adaptive_max'):
            status = 'overrun' if result['processed'] > run['adaptive_max'] else 'complete' if result['valid'] >= run['minimum'] else 'partial'
        if run['returncode'] or run['timed_out'] or run['cancelled']:
            status = 'interrupted'
        if run.get('mve_metrics'):
            result.update(mve_passed=status=='complete' and result['processed']==planned,metrics=run['mve_metrics'])
        return dict(result, status=status, source=source, path=path)
    except (OSError, ValueError, RecursionError, IndexError, OverflowError):
        return {'status': 'invalid'}


def cost_key(root, args, facts):
    if not args.cost_profile:
        return None
    from .task_environment import binding
    from .storage import config
    environment = binding(root, args.executor)
    mapping = next((row for row in reversed(records(root / '.reprostate/mappings.jsonl'))
                    if row.get('claim_id') == args.claim), {})
    files = mapping.get('code', []) + mapping.get('configs', []) + args.cost_input
    if not files:
        raise ValueError('History requires mapped code or --cost-input for version matching')
    hardware = {key: facts.get(key) for key in ('platform', 'python', 'cpu', 'gpu', 'memory_limit')}
    key = [args.claim, args.cost_profile, inputs(root, files), args.protocol, args.executor,
                   executor.image_for(root) if args.executor == 'opensandbox' else None, hardware, args.methods, args.evidence_kind,
                   args.batch_size, args.block_size, config(root)['task_id'], environment.get('sha256'),
                   environment['status'], args.split, args.input_hashes, args.method_count, args.repeats]
    settings = getattr(args,'settings_input',None) or getattr(args,'settings',None)
    if args.executor=='ssh':
        key.append(args.ssh_target)
    if getattr(args,'work_unit','samples')!='samples' or getattr(args,'population',None):
        key.extend([args.work_unit, args.population, args.protocol_filter])
    if settings:
        custom = {name:value for name,value in settings['planned'].items() if name not in experiment_settings.MANAGED}
        if custom:
            key.append(custom)
    return digest(key)


def estimate(history, key):
    points = []
    observations = []
    for run in reversed(history):
        result = run.get('completion', {})
        duration = run.get('measured_seconds')
        if (not key or run.get('cost_key') != key or run.get('returncode') != 0 or run.get('settings_mismatch') or run.get('settings_invalid')
                or run.get('timed_out') or run.get('cancelled') or run.get('phases_invalid')
                or result.get('status') != 'complete' or result.get('source') not in ('summary', 'predictions')
                or not duration or not math.isfinite(duration) or duration <= 0 or not result.get('valid')):
            continue
        if run.get('phases'):
            try:
                model = phases.costs(run, duration, result['valid'])
            except ValueError:
                continue
            if observations and (model['variable'] != observations[0]['variable'] or model['fixed'].keys() != observations[0]['fixed'].keys()):
                continue
            observations.append(dict(model, run_id=run['run_id']))
        points.append((result['valid'], duration, run['run_id']))
        if len(points) == 12:
            break
    if not points:
        return None
    if observations:
        fixed = {name:statistics.median(row['fixed'][name] for row in observations) for name in observations[0]['fixed']}
        overhead = statistics.median(row['overhead'] for row in observations)
        return dict(fixed=fixed, overhead=overhead, fixed_seconds=sum(fixed.values()) + overhead,
                    variable=observations[0]['variable'], seconds_per_sample=statistics.median(row['seconds_per_unit'] for row in observations),
                    runs=[row['run_id'] for row in observations])
    slopes = [(right - left) / (high - low) for low, left, _ in points for high, right, _ in points if high > low]
    slope = statistics.median(slopes) if slopes else 0
    fixed = statistics.median(duration - slope * size for size, duration, _ in points)
    if slope <= 0 or fixed < 0:
        fixed = 0
        slope = max(duration / size for size, duration, _ in points)
    return dict(fixed_seconds=fixed, seconds_per_sample=slope, runs=[ident for _, _, ident in points])
