import csv
from pathlib import Path
import re

from . import dependencies, executor, materials, sample_count
from .features import records
from .storage import read_json


def split_size(root, item):
    path = materials.safe_path(root, item['path'])
    if item.get('location') != 'remote':
        try:
            return sample_count.count_rows(path, item['sha256'])
        except csv.Error as error:
            raise ValueError('Malformed tabular split') from error
    from . import routing, sandbox_snapshots
    async def count(box, lease):
        if item.get('instance_tag') != executor.instance_tag(box.id):
            raise ValueError('Split instance expired; restore material first')
        script = Path(sample_count.__file__).read_text(encoding='utf-8')
        remote = executor.workdir(root) + '/' + path.relative_to(root).as_posix()
        return int(await sandbox_snapshots.checked(box, ['python3','-I','-c',script,remote,item['sha256']], 60))
    return routing.perform(root, count)


def prepare(root, args, previous):
    inventory = {row['path']:row for row in materials.load(root)['items']}
    mappings = {row['claim_id']:row for row in records(root/'.reprostate/mappings.jsonl') if row.get('claim_id') in args.claim_ids}
    mapped = {field:list(dict.fromkeys(name for row in mappings.values() for name in row.get(field,[])))
              for field in ('code','data','configs')}
    preview = read_json(root/'.reprostate/plans/preflight.json', {})
    candidates = [row for row in (previous, preview) if row.get('claim') == args.claim and row.get('evidence_kind') == args.evidence_kind]
    prior = max(candidates, key=lambda row:row.get('created_at',0), default={})
    required = {} if args.need else dict(prior.get('requirements', {}))
    for spec in args.need:
        kind, separator, name = spec.partition(':')
        if not separator and spec in inventory:
            name,kind,separator = spec,inventory[spec]['kind'],':'
        if not separator or kind not in materials.FOLDERS or not name:
            raise ValueError('Use --need KIND:workspace/path for each input of the selected route')
        required[materials.safe_path(root, name).relative_to(root).as_posix()] = kind
    if not args.need:
        for field in ('code','data','configs'):
            for name in mapped.get(field, []):
                if name in inventory:
                    required[name] = inventory[name]['kind']
        if args.work_unit!='fixed' and (not args.split or args.split == prior.get('split')):
            args.sample_file = args.sample_file or prior.get('sample_file')
            args.split = args.split or prior.get('split')
    if args.split and not args.sample_file:
        matches = [name for name,kind in required.items() if kind == 'dataset' and Path(name).stem.casefold() == args.split.casefold()
                   and Path(name).suffix.lower() in ('.csv','.tsv','.json','.jsonl','.ndjson')]
        if len(matches) == 1:
            args.sample_file = matches[0]
    if args.sample_file:
        args.sample_file = materials.safe_path(root,args.sample_file).relative_to(root).as_posix()
        required[args.sample_file] = 'dataset'
    args.requirements = required
    args.sample_basis = 'declared'
    args.input_hashes = {}
    for name, kind in required.items():
        item = inventory.get(name)
        if item and item['kind'] != kind:
            raise ValueError('Required input type conflicts with manifest: '+name)
        if item and item.get('status') == 'ready' and item.get('sha256'):
            args.input_hashes[name] = item['sha256']
    if args.sample_file in args.input_hashes:
        item = inventory[args.sample_file]
        if args.executor=='ssh' and item.get('location')=='remote':
            raise ValueError('SSH needs an approved local copy of the split, not an OpenSandbox reference')
        if materials.check(root,item) == 'ready':
            measured = split_size(root,item)
            if args.samples and measured != args.samples:
                raise ValueError(f'Split contains {measured} rows, not {args.samples}; confirm the unit and replan')
            args.samples = measured
            args.sample_basis = 'verified_rows'
    if not args.samples:
        raise ValueError('Provide --samples or a registered, available --sample-file')
    args.method_count = args.methods
    args.methods *= args.repeats
    if args.methods > 10**12:
        raise ValueError('Too many method repetitions')
    entries = args.entry or mapped.get('code', [])
    args.compatibility = inspect_entries(root, entries)
    return prior


def inspect_entries(root, entries):
    hints = []
    for name in entries[:24]:
        path = materials.safe_path(root, name)
        if not path.is_file() or path.stat().st_size > 512*1024 or path.suffix not in ('.py','.sh'):
            continue
        text = path.read_text(encoding='utf-8', errors='replace')
        signals = []
        if re.search(r'\.cuda\s*\(|["\x27]cuda(?::\d+)?["\x27]|\b(?:torchrun|deepspeed|nccl)\b',text):
            signals.append('gpu_or_distributed')
        if re.search(r'from_pretrained\s*\(|torch\.load\s*\(|load_weights\s*\(',text):
            signals.append('weights')
        if signals:
            hints.append(dict(path=name, signals=signals))
    return hints


def review(root, args, facts):
    from .task_environment import binding
    environment = binding(root, args.executor)
    warnings = []
    signals = {signal for row in args.compatibility for signal in row['signals']}
    if not facts.get('gpu') and 'gpu_or_distributed' in signals:
        warnings.append('入口含 GPU 或分布式调用，先确认 CPU 兼容性或切换复现路径')
    if 'weights' in signals and 'model' not in args.requirements.values():
        warnings.append('入口涉及权重加载，请核对模型与检查点清单')
    if args.evidence_kind in ('training','inference') and not args.memory_mb:
        warnings.append('峰值内存未确认，批量执行前先验证模型加载和代表性样本')
    python = environment.get('python') or facts.get('python')
    if python:
        for row in dependencies.discover(root):
            if environment['status'] == 'ready':
                absent = sorted(set(row.get('packages', [])) - environment['packages'].keys())
                if absent:
                    warnings.append(row['path'] + ' 在任务环境快照中未找到：' + ', '.join(absent[:12]))
            if row.get('python'):
                try:
                    from pip._vendor.packaging.specifiers import SpecifierSet
                    if python not in SpecifierSet(row['python']):
                        warnings.append('Python 版本不满足 '+row['path']+' 的声明')
                except (ImportError, ValueError):
                    warnings.append('请核对 Python 版本声明：'+row['path'])
    return warnings
