"""Declared paper settings, planned changes and artifact-reported parameters."""
import math
import re


MANAGED = {'samples','methods','epochs','batch_size','seed','repeats','split'}
IDENTITY = {'model','model_version','dataset','dataset_version','method','split'}
PRECISIONS = {'float16':'fp16','fp16':'fp16','float32':'fp32','fp32':'fp32','float64':'fp64','fp64':'fp64',
              'bfloat16':'bf16','bf16':'bf16'}


def label(value, maximum=160):
    if not isinstance(value,str) or not value.strip() or len(value)>maximum or not value.isprintable():
        raise ValueError('Use a short, non-empty experiment label')
    return value.strip()


def pairs(entries, metrics=False):
    result = {}
    for entry in entries:
        name, separator, value = entry.partition('=')
        name = label(name,64)
        if not metrics:
            name = re.sub(r'[ -]+','_',name.lower())
            if not re.fullmatch(r'[a-z][a-z0-9_]*',name) or re.search(r'password|secret|api_?key|token$|credential',name):
                raise ValueError('Use non-sensitive parameter names such as batch_size or model')
        if not separator or name in result or len(result)>=32:
            raise ValueError('Specify up to 32 unique NAME=VALUE pairs')
        value = label(value)
        result[name] = PRECISIONS.get(value.lower(), value) if not metrics and name in ('dtype','precision') else value
    return result


def tolerances(args):
    metrics = pairs(args.metric,metrics=True)
    result = {}
    for field,entries in [('abs_tol',args.tolerance),('rel_tol',args.relative_tolerance)]:
        for name,text in pairs(entries,metrics=True).items():
            value = float(text)
            if name not in metrics or not math.isfinite(float(metrics[name])) or not math.isfinite(value) or value<0:
                raise ValueError('Register finite nonnegative tolerances for declared numeric metrics only')
            result.setdefault(name,dict(abs_tol=0.,rel_tol=0.))[field] = value
    return result


def apply_criterion(args,goal):
    metrics = goal.get('metrics',{})
    if not args.metric and len(metrics)==1:
        args.metric = next(iter(metrics))
    if metrics and (args.metric not in metrics or float(metrics[args.metric])!=float(args.expected)):
        raise ValueError('Match --metric and --expected to the registered reference value')
    criterion = goal.get('tolerances',{}).get(args.metric)
    for field in ('abs_tol','rel_tol'):
        supplied = getattr(args,field)
        if criterion and supplied is not None and supplied!=criterion[field]:
            raise ValueError('Do not change a preregistered tolerance after execution')
        value = criterion[field] if criterion else supplied or 0.
        if not math.isfinite(value) or value<0:
            raise ValueError('Tolerance must be finite and nonnegative')
        setattr(args,field,value)
    if not math.isfinite(args.rel_tol*abs(float(args.expected))):
        raise ValueError('Expected value and effective tolerance must be finite')
    source = 'preregistered' if criterion else 'posthoc' if args.abs_tol or args.rel_tol else 'exact'
    args.plan_evidence = dict(getattr(args,'plan_evidence',{}),tolerance_source=source)


def prepare(args, claim, prior):
    planned = pairs(args.setting)
    if MANAGED.intersection(planned):
        raise ValueError('Use dedicated planning options for samples, methods, epochs, batch size, split, repeats and seed')
    original = pairs(args.original_setting)
    results = {name.lower() for name in claim.get('metrics', {})} | {name.lower() for name in args.metric}
    if results.intersection(planned.keys() | original.keys()):
        raise ValueError('Expected results belong in claim --metric NAME=VALUE, not in experimental settings')
    if 'samples' in original:
        raise ValueError('Declare the original population with --samples or --sample-file')
    previous = prior.get('settings',{}) if args.alignment=='unspecified' else {}
    if previous:
        planned = {**{key:value for key,value in previous['planned'].items() if key not in MANAGED},**planned}
        original = {**{key:value for key,value in previous['original'].items() if key not in ('samples','epochs','batch_size')},**original}
        args.alignment = previous['alignment']
        args.change_reason = args.change_reason or previous.get('reason')
        if max(len(planned),len(original))>32:
            raise ValueError('Too many experiment settings')
    metrics = list(dict.fromkeys(label(name,64) for name in args.metric)) or previous.get('metrics') or list(claim.get('metrics',{}))
    if len(metrics)>32:
        raise ValueError('Too many experiment metrics')
    args.settings_input = dict(planned=planned, original=original, metrics=metrics, alignment=args.alignment,
                               reason=label(args.change_reason,500) if args.change_reason else '')


def describe(args, result):
    settings = args.settings_input
    planned, original = settings['planned'], settings['original']
    planned.update(samples=str(result['planned_samples']), methods=str(args.method_count), repeats=str(args.repeats), seed=str(args.seed))
    original['samples'] = str(args.samples)
    if args.split:
        planned['split'] = label(args.split)
    for key, value, proposed in [('epochs',args.epochs,result['planned_epochs']),('batch_size',args.batch_size,result['planned_batch'])]:
        if value is not None:
            if original.get(key,str(value)) != str(value):
                raise ValueError('Use the original training parameters in --epochs and --batch-size')
            original[key] = str(value)
            planned[key] = str(proposed)
    if original.keys() - planned.keys():
        raise ValueError('Each paper parameter needs a matching planned value')
    changed = {key for key in original if original[key]!=planned[key]} - {'samples'}
    alignment = settings['alignment']
    if changed & IDENTITY:
        alignment = 'substitute'
    elif changed and alignment!='substitute':
        alignment = 'adjusted'
    settings['alignment'] = alignment
    settings['sample_scope'] = 'reduced' if result['planned_samples']<args.samples or args.block_size else 'full'
    if alignment in ('adjusted','substitute'):
        extra = [f'{key}: {original[key]} → {planned[key]}' for key in sorted(changed - {'epochs','batch_size'})]
        if alignment=='substitute':
            extra.insert(0,'替代方案')
        elif not changed:
            extra.append('参数调整')
        result['protocol_changes'].extend(extra)
        result['scope'] = 'reduced'
        if extra and (args.strategy=='full' or result['scale_policy']['mode']=='original'):
            result.update(status='blocked',full_fallback=False)
            result['reasons'].append('严格模式不允许更换实验方案或参数')
        elif result['status']=='ready':
            result.update(status='needs_approval')
            result['reasons'].append('实验方案有变化，请核对后确认')
    result['settings'] = settings


def observe(run, values, name):
    if not isinstance(values,dict) or not values or len(values)>32:
        raise ValueError('Invalid actual_settings')
    scalars = []
    for key,value in values.items():
        if not isinstance(key,str) or '=' in key or key!=key.strip():
            raise ValueError('Invalid reported setting name')
        if isinstance(value,dict) and set(value) == {'value','note'}:
            label(value['note'],500)
            value = value['value']
        if type(value) not in (str,int,float,bool) or isinstance(value,float) and not math.isfinite(value):
            raise ValueError('Expected finite scalar experiment settings')
        scalars.append(f'{key}={value}')
    current = pairs(scalars)
    recorded = run.setdefault('reported_settings',{})
    if any(key in recorded and recorded[key]!=value for key,value in current.items()):
        raise ValueError('Conflicting reported settings')
    recorded.update(current)
    sources = run.setdefault('settings_sources',[])
    if name not in sources:
        sources.append(name)
    planned = dict(run.get('settings',{}).get('planned',{}))
    for key in ('precision','dtype'):
        if key in planned:
            planned[key] = PRECISIONS.get(planned[key].lower(),planned[key])
    run['settings_mismatch'] = sorted(key for key in recorded if key in planned and recorded[key]!=planned[key])
