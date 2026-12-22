"""Plan a comparable sample-based experiment without rewriting its original claim."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import random
import re
import sys
import time
import uuid

from . import compute, downloads, executor, experiment_settings, outcomes, phases, portfolio, task_environment
from .features import digest, inputs, records, require_claim, run_record
from .storage import read_json, relative_output, write_json


STATE = '.reprostate'
MIB = 1024**2
MODES = ('auto', 'full', 'reduced')
SCALES = ('auto', 'original', 'exact', 'cap', 'percent')


def positive(value):
    result = int(value)
    if not 0 < result <= 10**12:
        raise ValueError('Expected a positive count')
    return result


def add_commands(sub):
    plan = sub.add_parser('plan', help='Estimate a comparable sample budget; does not start experiments')
    plan.add_argument('--claim', required=True)
    plan.add_argument('--goal-output', action='append', default=[], help='Full pipeline: repeat CLAIM=artifact.json[:numeric_key] for every goal, including --claim')
    plan.add_argument('--input-list',help='Freeze local dataset paths and content digests from a JSON upload list')
    plan.add_argument('--preflight', action='store_true', help='Record a non-executable estimate before material acquisition')
    plan.add_argument('--samples', type=positive, help='Units in the selected split, not the whole dataset')
    plan.add_argument('--primary-samples',type=positive,help='Main evaluations, excluding additional controls')
    plan.add_argument('--auxiliary-samples',type=positive,help='Additional controls, included in total budget')
    plan.add_argument('--work-unit', default='samples', help='Unit name, or fixed for an indivisible artifact-producing job')
    plan.add_argument('--population', type=positive, help='Raw population before protocol filtering')
    plan.add_argument('--protocol-filter', help='Documented eligibility rule and source, not resource sampling')
    plan.add_argument('--sample-file', help='Registered CSV/TSV (header), JSONL or JSON array with one unit per row')
    plan.add_argument('--split', help='Name of the selected data split')
    plan.add_argument('--repeats', type=positive, default=1, help='Seed or repetition count per method')
    plan.add_argument('--need', action='append', default=[], help='Route input KIND:relative/path; repeat for the complete set')
    plan.add_argument('--entry', action='append', default=[], help='Inspect a Python or shell entry point without executing it')
    plan.add_argument('--strategy', choices=MODES)
    plan.add_argument('--scale', choices=SCALES, help='User-requested scope, supplied by Studio when active')
    plan.add_argument('--scale-value', type=positive, help='Sample count or integer percentage for the requested scope')
    plan.add_argument('--executor', choices=('local', 'opensandbox','ssh'))
    plan.add_argument('--methods', type=positive, default=1)
    plan.add_argument('--minimum', type=positive, default=1)
    plan.add_argument('--iid-margin', type=float, help='Absolute precision for one fixed-sample independent bounded mean')
    plan.add_argument('--confidence', type=float, default=.95)
    plan.add_argument('--epochs', type=positive)
    plan.add_argument('--min-epochs', type=positive)
    plan.add_argument('--batch-size', type=positive)
    plan.add_argument('--batch-item-mb', type=float, help='Measured additional host memory per item in a batch')
    plan.add_argument('--block-size', type=positive, help='Opt into bounded independent JSONL evaluation blocks')
    plan.add_argument('--target-samples', type=positive)
    plan.add_argument('--budget-seconds', type=positive)
    plan.add_argument('--new-budget', action='store_true', help='Owner explicitly starts a new CLI budget window')
    plan.add_argument('--reserve-seconds', type=positive, default=120)
    plan.add_argument('--setup-seconds', type=positive)
    plan.add_argument('--download-mb', type=positive)
    plan.add_argument('--download-rate', type=float, help='Measured download throughput in MiB per second')
    plan.add_argument('--max-download-mb', type=positive)
    plan.add_argument('--sharded', action='store_true')
    plan.add_argument('--memory-mb', type=positive)
    plan.add_argument('--disk-mb', type=positive)
    plan.add_argument('--requires-gpu', action='store_true')
    plan.add_argument('--pilot-run')
    plan.add_argument('--fixed-seconds', type=positive, help='Additional one-off work not in the measured workload, e.g. training or saving')
    plan.add_argument('--cost-profile', help='Stable model/data/precision/batch identity for comparable history')
    plan.add_argument('--cost-input', action='append', default=[], help='Versioned script, configuration or data manifest')
    plan.add_argument('--rate', type=float, help='Estimated individual method evaluations per second')
    plan.add_argument('--other-rate',type=float,help='Comparable throughput on the alternative environment, advisory only')
    plan.add_argument('--other-setup-seconds',type=positive,default=0)
    plan.add_argument('--transfer-seconds',type=positive,default=0)
    plan.add_argument('--seed', type=int, default=42)
    plan.add_argument('--protocol', default='', help='Sampling unit, split, controls, scoring and limitations')
    plan.add_argument('--evidence-kind', choices=('recompute', 'inference', 'training', 'evaluation', 'structure'), default='evaluation')
    plan.add_argument('--setting',action='append',default=[],help='Planned method, model, dataset or custom NAME=VALUE')
    plan.add_argument('--original-setting',action='append',default=[],help='Paper reference NAME=VALUE')
    plan.add_argument('--metric',action='append',default=[],help='Name of an evaluation metric')
    plan.add_argument('--alignment',choices=('unspecified','original','adjusted','substitute'),default='unspecified')
    plan.add_argument('--change-reason',help='Why the experiment differs from the paper')
    plan.set_defaults(handler=make_plan)
    approve = sub.add_parser('approve-plan', help='Explicitly approve one proposed reduction')
    approve.add_argument('plan_id')
    approve.add_argument('--expected-sha256')
    approve.add_argument('--decline-fallback', action='store_true')
    approve.add_argument('--decline', action='store_true')
    approve.add_argument('--fixed-blocks', action='store_true')
    approve.set_defaults(handler=approve_plan)
    task = sub.add_parser('task-plan', help='Review all current plans or approve a reviewed task digest')
    task.add_argument('--approve', metavar='DIGEST')
    task.set_defaults(handler=task_plan)
    review = sub.add_parser('review-run',help='Inspect an overrun with separate auxiliary controls before owner confirmation')
    review.add_argument('run_id')
    review.add_argument('--confirm',metavar='REVIEW_DIGEST')
    review.add_argument('--workspace',default='.')
    review.set_defaults(handler=review_run)
    sample = sub.add_parser('sample', help='Write a reproducible sample of JSONL rows; one independent unit per row')
    sample.add_argument('--plan', dest='plan_id', required=True)
    sample.add_argument('--input', required=True)
    sample.add_argument('--output', required=True)
    sample.add_argument('--stratum')
    sample.set_defaults(handler=sample_rows)
    for parser in (plan, approve, task, sample):
        parser.add_argument('--workspace', default='.')
    run = sub.choices['run']
    run.add_argument('--question',help='Scientific uncertainty to resolve in this exploration')
    run.add_argument('--stop-when',help='Criterion for ending exploration')
    run.add_argument('--pilot-input', action='append', default=[])
    run.add_argument('--work-unit', help='Pilot workload unit; must match the plan')
    run.add_argument('--reuse-phase', help='Reuse a verified phase output from the same plan: RUN:PHASE')
    run.add_argument('--plan', dest='plan_id')
    run.add_argument('--predictions', help='Declared JSONL artifact with one unique sample_id and prediction per row')
    run.add_argument('--resume-blocks', action='store_true')
    run.add_argument('--checkpoint', help='New declared training checkpoint; use @checkpoint and @resume in the command')
    run.add_argument('--pilot-samples', type=positive, help='Total method evaluations in this calibration run')
    run.add_argument('--require-package', action='append', default=[], help='Require a distribution in the bound task environment before launch')


def constraints(root):
    limits = read_json(root / STATE / 'plugin/planning-limits.json', {})
    if (os.getenv('PAPEREXEC_DEADLINE') and limits.get('deadline', 0) <= time.time()
            and limits.get('studio_deadline') != os.getenv('PAPEREXEC_DEADLINE')):
        limits.pop('deadline', None)
    execution = read_json(root / STATE / 'plugin/execution.json', {})
    phase = read_json(root / STATE / 'plugin/phase.json', {})
    deadlines = [limits.get('deadline'), execution.get('deadline'), os.getenv('PAPEREXEC_DEADLINE'),
                 os.getenv('PAPEREXEC_PLUGIN_BUDGET_DEADLINE')]
    if phase.get('execution_id') == execution.get('execution_id'):
        deadlines.append(phase.get('deadline'))
    deadlines = [float(value) for value in deadlines if value is not None]
    if not all(math.isfinite(value) for value in deadlines):
        raise ValueError('Invalid task deadline')
    caps = [int(value) for value in (os.getenv('PAPEREXEC_MAX_MB'), limits.get('max_mb')) if value is not None]
    return min(deadlines, default=None), min(caps) if caps else downloads.allowance(root)


def remaining(root):
    deadline, _ = constraints(root)
    return None if deadline is None else max(0, int(deadline - time.time()))


def requested_scope(args):
    selected = os.getenv('PAPEREXEC_SCALE')
    policy = json.loads(selected) if selected else dict(mode=args.scale or 'auto', value=args.scale_value, minimum=1)
    if selected and (args.scale or args.scale_value):
        if (not os.getenv('PAPEREXEC_STUDIO_ORIGIN') or policy['mode'] != 'auto' or args.strategy != 'auto'
                or args.scale not in ('exact', 'cap', 'percent', 'auto')):
            raise ValueError('Use Studio to change the requested scale')
        args.workspace_scale = policy
        policy = dict(policy, mode=args.scale, value=args.scale_value)
    mode, value = policy['mode'], policy.get('value')
    if mode not in SCALES or (mode in ('auto', 'original')) != (value is None):
        raise ValueError('Provide --scale-value only for exact, cap or percent')
    args.minimum = max(args.minimum, positive(policy['minimum']))
    if args.iid_margin is not None:
        if (not .000001 <= args.iid_margin < 1 or not 0 < args.confidence < 1 or args.block_size
                or args.evidence_kind != 'evaluation' or args.methods != 1):
            raise ValueError('Precision requires a single fixed-size IID [0,1] evaluation and valid margin/confidence')
        args.statistical_minimum = math.ceil(math.log(2 / (1 - args.confidence)) / (2 * args.iid_margin**2))
        args.minimum = max(args.minimum, args.statistical_minimum)
    elif args.confidence != .95:
        raise ValueError('Specify --iid-margin for a confidence target')
    if args.epochs or args.min_epochs:
        if (args.evidence_kind != 'training' or not args.epochs or (args.min_epochs or 1) > args.epochs
                or args.cost_profile):
            raise ValueError('Use training, original epochs and an explicit per-epoch rate or Pilot, not history')
    if args.batch_item_mb is not None and (not args.batch_size or args.memory_mb is None or args.requires_gpu
            or not math.isfinite(args.batch_item_mb) or args.batch_item_mb <= 0 or args.cost_profile):
        raise ValueError('Batch sizing requires CPU fixed memory, original batch and measured per-item memory without history')
    if args.block_size and (args.evidence_kind not in ('evaluation', 'inference')
            or args.cost_profile or args.fixed_seconds
            or args.strategy == 'full' or mode in ('original', 'exact') or args.sharded or args.batch_item_mb is not None):
        raise ValueError('Adaptive blocks require independent evaluation/inference, fixed inputs and adjustable scope')
    requested = args.samples
    if mode == 'percent':
        if not 1 <= value <= 100:
            raise ValueError('Percentage must be between 1 and 100')
        requested = args.samples * value // 100
    elif mode in ('exact', 'cap'):
        requested = min(args.samples, positive(value)) if mode == 'cap' else positive(value)
    return policy, requested


def calculate(args, facts, seconds, download_left, rate, request=None, fixed_seconds=0, *, offer_fallback=False, compute_seconds=None):
    if rate is not None and (not math.isfinite(rate) or rate <= 0 or rate > 1e12):
        raise ValueError('Use a finite positive rate')
    policy, requested = request or requested_scope(args)
    if (args.target_samples or 0) > args.samples:
        raise ValueError('Proposed target must not exceed original samples')
    capacity = args.samples
    reasons = []
    if args.requires_gpu and not facts.get('gpu'):
        reasons.append('已检测到显卡，请先准备并验证任务 GPU 环境后重新规划' if facts.get('gpu_devices') else '需要 GPU，但执行环境尚未验证可用 GPU')
    for field, needed, label in [('memory_available', args.memory_mb, '可用内存'), ('disk_free', args.disk_mb, '磁盘空间')]:
        if needed and (facts.get(field) is None or needed * MIB > facts[field] * .8):
            reasons.append(label + '不足或未知，固定开销不能靠抽样消除')
    review_download = False
    if args.download_mb and args.download_mb > download_left:
        if downloads.automatic() and not args.max_download_mb:
            review_download = True
        elif not args.sharded:
            reasons.append('整包下载超过剩余额度，需寻找独立分片或已缓存材料')
        else:
            capacity = min(capacity, args.samples * download_left // args.download_mb)
    if args.download_mb and facts.get('disk_free') is not None:
        disk_mb = max(0, int(facts['disk_free'] * .8 / MIB) - (args.disk_mb or 0))
        if args.sharded:
            capacity = min(capacity, args.samples * disk_mb // args.download_mb)
        elif args.download_mb > disk_mb:
            reasons.append('下载与解压所需磁盘空间超出安全余量')
    work = None if seconds is None else max(0, seconds - args.reserve_seconds - (args.setup_seconds or 0) - math.ceil(fixed_seconds))
    epochs = args.epochs or 1
    batch = args.batch_size
    if args.batch_item_mb is not None:
        spare = (facts.get('memory_available') or 0) * .8 / MIB - args.memory_mb
        while batch > 1 and batch * args.batch_item_mb > spare:
            batch //= 2
        if batch * args.batch_item_mb > spare:
            reasons.append('单条样本的批内存需求超过可用空间')
    transfer = 0
    if args.download_rate is not None:
        if not args.download_mb or not math.isfinite(args.download_rate) or args.download_rate <= 0:
            raise ValueError('Download rate requires a positive size and a finite measured rate')
        transfer = args.download_mb / args.download_rate
        if work is not None and not args.sharded:
            work = max(0, work - math.ceil(transfer))
    charge_transfer = work is not None
    if compute_seconds is not None:
        available = max(0, compute_seconds - math.ceil(fixed_seconds))
        if work is None or available < work:
            work = available
    upper = min(capacity, requested, args.target_samples or args.samples)
    if args.block_size and (work is None or upper > min(500000, args.block_size * 1000) or not args.protocol or not args.cost_input):
        reasons.append('分块需设置总预算、协议、版本输入 --cost-input，且不超过 50 万样本和 1000 块')
    indivisible = getattr(args,'work_unit',None) == 'fixed'
    if work is not None:
        if indivisible:
            if (compute_seconds is not None and fixed_seconds > compute_seconds or seconds is not None and
                    fixed_seconds + args.reserve_seconds + (args.setup_seconds or 0) + math.ceil(transfer) > seconds):
                reasons.append('固定工作量超出剩余预算，不可抽样缩减')
        elif not work:
            reasons.append('剩余时间不足以完成准备、验证与回传')
        elif rate:
            per_transfer = transfer / args.samples if args.sharded and charge_transfer else 0
            if args.min_epochs and upper:
                affordable = math.floor((work * .8 / upper - per_transfer) * rate / args.methods)
                epochs = max(args.min_epochs, min(epochs, affordable))
            per_unit = epochs * args.methods / rate + per_transfer
            capacity = min(capacity, math.floor(work * .8 / per_unit))
    if capacity < args.minimum:
        reasons.append('资源允许的样本数小于研究要求的最低样本量，仅可检查流程')
    target = min(capacity, requested, args.target_samples or args.samples)
    fallback = (offer_fallback and policy['mode'] == 'original' and args.strategy == 'full'
                and target == capacity < requested and not reasons and target >= args.minimum)
    if target < requested and not fallback and (policy['mode'] in ('original', 'exact') or args.strategy == 'full'):
        reasons.append('无法满足约定规模；严格模式不允许缩减')
    if target < args.minimum:
        reasons.append('指定样本量不足，不能支持目标结论')
    changes = []
    if args.epochs and args.epochs != epochs:
        changes.append(f'Epoch {args.epochs} → {epochs}')
    if batch != args.batch_size:
        changes.append(f'Batch Size {args.batch_size} → {batch}')
    if changes and (args.strategy == 'full' or policy['mode'] == 'original'):
        reasons.append('严格模式不允许改变训练或批处理协议')
    scope = 'full' if target == args.samples and not changes and not args.block_size else 'reduced'
    status = 'ready'
    if reasons:
        status = 'blocked'
    elif review_download and (not args.sharded or args.download_mb * target > download_left * args.samples):
        status = 'needs_download'
        reasons.append('预计下载量超过自动额度。请先确认具体材料、复用本地文件或选择独立分片，获取后重新规划。')
    elif work is not None and not rate and not indivisible:
        status = 'needs_pilot'
        reasons.append('时间受限但吞吐未知，请运行代表性 Pilot 后重新规划')
    elif fallback:
        status = 'needs_approval'
        reasons.append(f'当前预算或资源不足以完成全量实验。是否仅本次改用智能规划，执行 {target}/{requested} 条样本？')
    elif changes or (args.block_size and args.strategy == 'auto'):
        status = 'needs_approval'
        reasons.append('请确认协议调整：' + ('；'.join(changes) if changes else f'允许按耗时在 {args.minimum}–{upper} 条之间调整'))
    elif target < requested and args.strategy == 'auto':
        status = 'needs_approval'
        reasons.append('低于约定规模，请确认这份计划；减量结果不计入原目标通过数')
    elif getattr(args, 'workspace_scale', None) and (target < args.samples or getattr(args, 'replaces_scope', False)):
        status = 'needs_approval'
        reasons.append('根据本次对话拟定的实验规模，请确认数量与目标一致。')
    return dict(status=status, scope=scope, reasons=reasons, capacity=capacity, planned_samples=target,
                full_fallback=fallback and status == 'needs_approval',
                scale_policy=policy, requested_samples=requested,
                planned_epochs=epochs if args.epochs else None, planned_batch=batch, protocol_changes=changes,
                adaptive_max=upper if args.block_size else None,
                work_seconds=work, rate=rate, estimated_compute_seconds=math.ceil(fixed_seconds + target * epochs * args.methods / rate) if rate else fixed_seconds if indivisible else None,
                estimated_download_seconds=math.ceil(transfer * (target / args.samples if args.sharded else 1)))


def current(root):
    return read_json(root / STATE / 'plans/current.json', {})


def load_plan(root, ident):
    if not re.fullmatch('plan-[0-9a-f]{12}', ident):
        raise ValueError('Invalid plan ID')
    folder = root / STATE / 'plans'
    plan = read_json(folder / (ident + '.json'), {})
    routes = current(root)
    if not plan or any(routes.get(goal) != ident for goal in portfolio.goals(plan)):
        raise ValueError('Unknown or superseded plan; inspect the latest version')
    approval = read_json(folder / 'approvals.json', {}).get(ident) or read_json(folder / (ident + '.approval.json'), {})
    if approval:
        portfolio.apply_decision(plan, approval, executor.fingerprint(folder / (ident + '.json')))
    return compute.availability(plan,compute.summary(root,compute.limit())) if compute.limit() else plan


def enforce_settings(plan):
    if plan['executor']=='ssh' and plan.get('ssh_target')!=os.environ.get('PAPEREXEC_SSH_TARGET'):
        raise ValueError('SSH destination changed; replan for the selected server')
    selected = os.getenv('PAPEREXEC_SCALE')
    limits = workspace_limits()
    previous = plan.get('workspace_limits') or {}
    prior_compute = previous.get('compute_seconds')
    if (plan.get('training_inputs') and prior_compute and plan.get('status') == 'ready'
            and (not compute.limit() or compute.limit() >= prior_compute)):
        limits['compute_seconds'] = prior_compute
    if ((selected and plan.get('workspace_scale', plan.get('scale_policy')) != json.loads(selected))
            or (selected and previous != limits)
            or os.getenv('PAPEREXEC_STRATEGY', plan['strategy']) != plan['strategy']
            or os.getenv('PAPEREXEC_EXECUTOR', plan['executor']) != plan['executor']
            or (plan.get('deadline') and plan['deadline'] <= time.time())):
        raise ValueError('Plan expired or workspace settings changed; replan before sampling or execution')


def workspace_limits():
    limits = {name: os.getenv(name) for name in ('PAPEREXEC_MAX_MB', 'PAPEREXEC_DEADLINE')}
    if compute.limit():
        limits['compute_seconds'] = compute.limit()
    return limits


def missing_inputs(root, claim, requirements=None, hashes=None):
    from . import materials
    inventory = {item['path']:item for item in materials.load(root)['items']}
    needed = {name:item['kind'] for name,item in inventory.items() if item.get('required')
              and (not item.get('claims') or claim in item['claims'])}
    needed.update(requirements or {})
    missing = []
    for name, kind in needed.items():
        item = inventory.get(name, {})
        if (item.get('kind') != kind or item.get('status') != 'ready' or not item.get('sha256')
                or (name in (hashes or {}) and hashes[name] != item['sha256']) or materials.check(root,item) != 'ready'):
            missing.append(name)
    return missing


def goal_outputs(root, args):
    outputs = {}
    originals = {row['id'] for row in records(root / STATE / 'claims.jsonl') if not row.get('parent_claim')}
    for entry in args.goal_output:
        goal, _, selection = entry.partition('=')
        name, separator, key = selection.partition(':')
        if goal not in originals or goal in outputs or not name or (separator and (not key or not name.endswith('.json'))):
            raise ValueError('Use one --goal-output CLAIM=path[:numeric_key] per original goal')
        outputs[goal] = dict(path=relative_output(root, name), key=key or None)
    if outputs and args.claim not in outputs:
        raise ValueError('Include the primary --claim in --goal-output')
    return outputs


def make_plan(args):
    root = Path(args.workspace)
    require_claim(root, args.claim)
    if not re.fullmatch('[A-Za-z0-9_-]+', args.claim):
        raise ValueError('Invalid claim ID')
    if any(item.get('parent_claim') and item['id'] == args.claim for item in records(root / STATE / 'claims.jsonl')):
        raise ValueError('Replan from the original claim')
    for field, variable, default in [('executor', 'PAPEREXEC_EXECUTOR', 'local'), ('strategy', 'PAPEREXEC_STRATEGY', 'auto')]:
        choice = getattr(args, field)
        selected = os.getenv(variable)
        if selected and choice and choice != selected:
            raise ValueError('Conflicting workspace ' + field)
        setattr(args, field, selected or choice or default)
    if args.strategy not in MODES or args.executor not in ('local', 'opensandbox','ssh'):
        raise ValueError('Invalid planning settings')
    if args.executor=='ssh':
        from . import ssh_profiles
        if args.block_size or args.other_rate:
            raise ValueError('SSH does not support adaptive blocks or automatic environment comparison')
        server = ssh_profiles.load()
        args.ssh_target = ssh_profiles.identifier(server['profile'])
    args.work_unit = experiment_settings.label(args.work_unit, 32)
    if args.primary_samples or args.auxiliary_samples:
        if not args.primary_samples or not args.auxiliary_samples or args.sample_file or args.block_size or args.work_unit=='fixed':
            raise ValueError('Provide primary and auxiliary counts together for a non-adaptive workload')
        total = positive(args.primary_samples+args.auxiliary_samples)
        if args.samples and args.samples!=total:
            raise ValueError('Workload mismatch: --samples must include both primary and auxiliary work')
        args.samples = total
    if args.work_unit == 'fixed':
        if (not args.fixed_seconds or args.samples or args.sample_file or args.split or args.population or args.rate or args.pilot_run
                or args.epochs or args.block_size or args.iid_margin or args.target_samples or args.cost_profile or args.sharded
                or args.methods != 1 or args.repeats != 1 or args.minimum != 1 or args.other_rate or args.batch_size):
            raise ValueError('Indivisible tasks use --work-unit fixed --fixed-seconds N without sampling or rate options')
        args.samples = 1
    args.goal_outputs = goal_outputs(root, args)
    args.claim_ids = list(dict.fromkeys([args.claim, *args.goal_outputs]))
    routes = current(root)
    previous = routes.get(args.claim)
    from . import prerequisites
    original = load_plan(root,previous) if previous else {}
    if (any(routes.get(goal) not in (None, previous) for goal in args.claim_ids) or
            original and (original['claim']!=args.claim or not set(portfolio.goals(original)).issubset(args.claim_ids))):
        raise ValueError('Replan the complete shared group; do not silently replace or split other plans')
    prior = prerequisites.prepare(root, args, original)
    args.input_list = args.input_list or prior.get('input_list')
    if args.input_list:
        args.dataset_inputs = executor.dataset_inputs(root,args.input_list)
    if not args.population and not args.protocol_filter:
        args.population = prior.get('population')
        args.protocol_filter = prior.get('protocol_filter')
    if bool(args.population) != bool(args.protocol_filter) or (args.population and args.population < args.samples):
        raise ValueError('Specify --population >= eligible --samples together with --protocol-filter and its source')
    if args.protocol_filter:
        args.protocol_filter = experiment_settings.label(args.protocol_filter, 500)
    claim_record = next(row for row in records(root / STATE / 'claims.jsonl') if row['id']==args.claim)
    members = [row for row in records(root / STATE / 'claims.jsonl') if row['id'] in args.claim_ids]
    args.depends_on = list(dict.fromkeys(goal for row in members for goal in row.get('depends_on', []) if goal not in args.claim_ids))
    args.result_bindings = {}
    for row in members:
        for name, binding in row.get('result_bindings', {}).items():
            if binding.split(':')[1] in args.claim_ids or args.result_bindings.get(name, binding) != binding:
                raise ValueError('Conflicting or internal result bindings require separate plans')
            args.result_bindings[name] = binding
    experiment_settings.prepare(args,claim_record,prior)
    if previous and os.getenv('PAPEREXEC_STUDIO_ORIGIN') and args.strategy == 'auto' and os.getenv('PAPEREXEC_SCALE'):
        prior = load_plan(root, previous)
        pending_reset = prior.get('replaces_scope') and not prior.get('approved')
        if (prior.get('workspace_scale') == json.loads(os.environ['PAPEREXEC_SCALE'])
                and (prior['scale_policy']['mode'] != 'auto' or pending_reset)):
            if args.scale is None and args.scale_value is None:
                args.scale, args.scale_value = prior['scale_policy']['mode'], prior['scale_policy']['value']
                args.replaces_scope = bool(pending_reset)
            else:
                args.replaces_scope = True
    request = requested_scope(args)
    if args.work_unit == 'fixed' and (request[0]['mode'] not in ('auto','original') or args.minimum!=1):
        raise ValueError('Sample constraints cannot be applied to fixed work')
    limits = root / STATE / 'plugin/planning-limits.json'
    saved = read_json(limits, {})
    if args.new_budget:
        if not args.budget_seconds or os.getenv('PAPEREXEC_STUDIO_ORIGIN'):
            raise ValueError('Use Studio settings or explicitly supply a new CLI --budget-seconds')
        saved.pop('deadline', None)
        saved.pop('seconds', None)
    if args.budget_seconds:
        deadline = time.time() + args.budget_seconds
        if (os.getenv('PAPEREXEC_DEADLINE') and saved.get('deadline', 0) <= time.time()
                and saved.get('studio_deadline') != os.getenv('PAPEREXEC_DEADLINE')):
            saved.pop('deadline', None)
            saved.pop('seconds', None)
        saved['studio_deadline'] = os.getenv('PAPEREXEC_DEADLINE')
        saved['deadline'] = min(saved.get('deadline', deadline), deadline)
        saved['seconds'] = min(saved.get('seconds', args.budget_seconds), args.budget_seconds)
    if args.max_download_mb and downloads.automatic():
        raise ValueError('Use acquire --request-mb for specific materials instead of changing the Studio allowance')
    if args.max_download_mb:
        saved['max_mb'] = args.max_download_mb
    rate = args.rate
    calibration = None
    if args.pilot_run:
        pilot = run_record(root, args.pilot_run)
        if args.executor=='ssh' and pilot.get('ssh_target')!=args.ssh_target:
            raise ValueError('Pilot ran on a different SSH destination; recalibrate')
        if pilot.get('work_unit','samples') != args.work_unit:
            raise ValueError('Pilot work unit changed; recalibrate')
        args.pilot_inputs = pilot.get('pilot_inputs', [])
        args.pilot_environment = pilot.get('environment_sha256')
        check_versions(root, args.pilot_inputs)
        if (rate is not None or pilot.get('returncode') != 0 or pilot.get('scope') != 'pilot'
                or pilot.get('executor') != args.executor or pilot.get('parent_claim') != args.claim
                or not pilot.get('duration_seconds')):
            raise ValueError('Use a successful Pilot on the same executor and claim, without --rate')
        if pilot.get('timed_out') or pilot.get('cancelled') or pilot.get('environment_sha256') != task_environment.binding(root, args.executor).get('sha256'):
            raise ValueError('Pilot interrupted or task environment changed; recalibrate')
        calibration = phases.calibration(root, pilot)
        rate = 1 / calibration['seconds_per_unit']
    if saved:
        write_json(limits, saved)
    deadline, maximum = constraints(root)
    if downloads.automatic() and (saved.get('max_mb') or not downloads.dynamic() and maximum < 500):
        args.max_download_mb = maximum
    if deadline and deadline <= time.time():
        raise ValueError('Task budget exhausted')
    check_gpu = args.requires_gpu or any('gpu_or_distributed' in row['signals'] for row in args.compatibility)
    if args.executor=='ssh':
        facts = ssh_profiles.observations(args.ssh_target)
    elif check_gpu and args.executor == 'local':
        facts = dict(executor.resources.observe(root, check_gpu=True), executor='local')
    else:
        facts = executor.inspect(root, 'local' if args.executor == 'local' else 'probe')
    if check_gpu:
        task_environment.apply_accelerator(facts, task_environment.binding(root, args.executor))
    materials = read_json(root / 'materials/manifest.json', {})
    used = downloads.used_bytes(materials.get('items', []))
    left = max(0, maximum - math.ceil(used / MIB))
    key = outcomes.cost_key(root, args, facts)
    history = outcomes.estimate(records(root / STATE / 'runs.jsonl'), key) if key and rate is None else None
    if history:
        rate = args.methods / history['seconds_per_sample']
    wall = remaining(root)
    budget_state = compute.summary(root,compute.limit())
    available = budget_state['remaining']
    fixed = (args.fixed_seconds or 0) + (calibration or history or {}).get('fixed_seconds', 0)
    result = calculate(args, facts, wall, left, rate, request, fixed, compute_seconds=available,
                       offer_fallback=bool(os.getenv('PAPEREXEC_STUDIO_ORIGIN') and os.getenv('PAPEREXEC_SCALE')))
    experiment_settings.describe(args,result)
    if args.primary_samples and result['planned_samples']!=args.samples:
        result.update(status='blocked',full_fallback=False,reasons=['请分别规划缩减后的主要实验和辅助验证数量'])
    if args.work_unit == 'fixed':
        result['sample_basis'] = 'fixed'
        for group in ('planned','original'):
            result['settings'][group].pop('samples', None)
    selection = [args.population, args.protocol_filter, args.samples]
    baseline = original.get('filter_baseline') or ([original.get('population'), original.get('protocol_filter'), original['samples']] if original else selection)
    result['filter_baseline'] = baseline
    if selection != baseline:
        if args.protocol_filter or baseline[1]:
            result.update(scope='reduced', full_fallback=False)
            result['protocol_changes'].append('数据筛选协议变更')
            if args.strategy == 'full' or request[0]['mode'] == 'original':
                result['status'] = 'blocked'
            elif result['status'] == 'ready':
                result['status'] = 'needs_approval'
            result['reasons'].append('数据筛选协议已变化，请核对范围与依据')
    if available is not None:
        result['compute_remaining'] = available
        if available < 1:
            result.update(status='blocked', reasons=['实验预算已用完，请汇总已有结果或增加总预算。'])
    result.update(cost_key=key, history=history, download_allowance_mb=maximum)
    result.update(calibration=calibration, fixed_compute_seconds=fixed, pilot_budget=compute.pilot_budget(root))
    profile = calibration or history or {}
    if profile.get('fixed') or profile.get('variable'):
        result['phase_seconds'] = dict(profile['fixed'])
        if profile.get('variable'):
            units = result['planned_samples'] * args.methods * (result['planned_epochs'] or 1)
            result['phase_seconds'][profile['variable']] = units / rate
    result['compatibility_warnings'] = prerequisites.review(root,args,facts)
    if calibration and calibration['source'] == 'declared':
        result['compatibility_warnings'].append('仅按申报量估算，实际数量未核实，不是实测吞吐')
    missing = sorted({name for goal in args.claim_ids for name in missing_inputs(root, goal, args.requirements, args.input_hashes)})
    if missing:
        result['missing_inputs'] = missing
        result['reasons'].append('缺少必要材料：' + ', '.join(missing))
        if result['status'] != 'blocked':
            result.update(status='needs_download', full_fallback=False)
    alternate_history = None
    if key and rate and args.other_rate is None and args.executor!='ssh':
        from copy import copy
        other = copy(args)
        other.executor = 'local' if args.executor == 'opensandbox' else 'opensandbox'
        other_facts = executor.inspect(root,'local') if other.executor == 'local' else executor.idle_lease(root).get('resources')
        if other_facts:
            alternate_history = outcomes.estimate(records(root/STATE/'runs.jsonl'),outcomes.cost_key(root,other,other_facts))
            if alternate_history:
                args.other_rate = args.methods / alternate_history['seconds_per_sample']
    if args.other_rate is not None:
        from .scheduler import compare
        if not rate:
            raise ValueError('Provide a comparable selected throughput or Pilot before comparison')
        result['comparison'] = compare(args.executor,result['planned_samples']*args.methods*(result['planned_epochs'] or 1),
            rate,args.other_rate,(args.setup_seconds or 0)+fixed,
            args.other_setup_seconds+(alternate_history or {}).get('fixed_seconds',0),args.transfer_seconds)
        result['comparison']['basis'] = 'history' if alternate_history else 'provided'
    if args.block_size:
        result['block_inputs'] = inputs(root, args.cost_input)
    if args.evidence_kind == 'training' and args.cost_input:
        result['training_inputs'] = inputs(root,args.cost_input)
    if args.goal_outputs and (result['scope'] != 'full' or args.block_size):
        raise ValueError('Shared outputs require a full non-adaptive plan; use separate plans for reduced experiments')
    ident = 'plan-' + uuid.uuid4().hex[:12]
    plan = {key: value for key, value in vars(args).items() if key not in ('handler', 'subcommand', 'workspace', 'setting',
            'original_setting','settings_input','metric','alignment','change_reason','goal_output')}
    plan.update(result, plan_id=ident, created_at=time.time(), deadline=deadline, download_left_mb=left, workspace_limits=workspace_limits(),
                resources=facts, original_samples=args.samples, execution_claim=args.claim if result['scope'] == 'full'
                else args.claim + '-R-' + ident[5:])
    plan['estimate_basis'] = 'pilot' if args.pilot_run else 'history' if plan.get('history') else 'assumption' if plan.get('rate') else 'unknown'
    if plan.get('rate'):
        plan['full_work_seconds'] = math.ceil(fixed + args.samples * args.methods * (args.epochs or 1) / plan['rate'])
    if args.work_unit == 'fixed':
        plan.update(full_work_seconds=fixed, estimate_basis='fixed')
    plan['background_recommended'] = (plan.get('estimated_compute_seconds') or 0) >= 30
    if calibration and calibration['source'] == 'declared':
        plan['estimate_basis'] = 'assumption'
    folder = root / STATE / 'plans'
    if args.preflight:
        plan.pop('plan_id')
        write_json(folder / 'preflight.json', plan)
        print(json.dumps(plan, ensure_ascii=False))
        return 0
    write_json(folder / (ident + '.json'), plan)
    write_json(folder / 'current.json', {**routes, **dict.fromkeys(args.claim_ids, ident)})
    print(json.dumps(compute.availability(plan,budget_state), ensure_ascii=False))
    return 0


def task_plan(args):
    root = Path(args.workspace)
    folder = root / STATE / 'plans'
    plans = []
    for ident in dict.fromkeys(current(root).values()):
        plan = load_plan(root, ident)
        plan['preview_sha256'] = executor.fingerprint(folder / (ident + '.json'))
        plans.append(plan)
    runs = records(root / STATE / 'runs.jsonl')
    routes = {goal:plan for plan in plans for goal in portfolio.goals(plan)}
    for plan in plans:
        plan['waiting_for'] = portfolio.prerequisites(plan, routes, runs, root)
    summary = portfolio.summarize(plans, runs)
    if args.approve is not None:
        if (os.getenv('PAPEREXEC_STUDIO_ORIGIN') or args.approve != summary['digest'] or not summary['pending']
                or summary['issues'] or summary['waiting'] or remaining(root) == 0):
            raise ValueError('User approval requires the current feasible task preview with outstanding proposals')
        approvals = read_json(folder / 'approvals.json', {})
        for plan in plans:
            if plan['plan_id'] in summary['pending']:
                enforce_settings(plan)
                approvals[plan['plan_id']] = dict(approved=True, at=time.time(), sha256=plan['preview_sha256'], task=args.approve)
        write_json(folder / 'approvals.json', approvals)
        summary['approved'] = summary['pending']
    else:
        summary['plans'] = plans
    print(json.dumps(summary, ensure_ascii=False))
    return 0


def approve_plan(args):
    root = Path(args.workspace)
    plan = load_plan(root, args.plan_id)
    if (os.getenv('PAPEREXEC_STUDIO_ORIGIN') or plan['status'] != 'needs_approval'
            or (plan['deadline'] and plan['deadline'] <= time.time())):
        raise ValueError('Approval requires an outstanding proposal and an explicit user action outside the agent')
    folder = root / STATE / 'plans'
    checksum = executor.fingerprint(folder / (args.plan_id + '.json'))
    if args.expected_sha256 and args.expected_sha256 != checksum:
        raise ValueError('Plan changed since preview; refresh and review before approval')
    decline = args.decline_fallback or args.decline
    if not decline and (plan.get('executor')=='ssh' or os.getenv('PAPEREXEC_EXECUTOR')=='ssh'):
        enforce_settings(plan)
    if args.decline_fallback and not plan.get('full_fallback'):
        raise ValueError('Only a full-scale fallback can be declined')
    if args.fixed_blocks and (decline or not plan.get('block_size')):
        raise ValueError('Fixed block approval requires a block proposal')
    if (plan.get('full_fallback') or decline or args.fixed_blocks or plan.get('workspace_scale')) and not args.expected_sha256:
        raise ValueError('Review the current preview before deciding')
    approvals = read_json(folder / 'approvals.json', {})
    approvals[args.plan_id] = {'approved': not decline, 'fixed_blocks': args.fixed_blocks, 'at': time.time(), 'sha256': checksum}
    write_json(folder / 'approvals.json', approvals)
    print(json.dumps({'declined' if decline else 'approved': args.plan_id}))
    return 0


def sample_rows(args):
    root = Path(args.workspace)
    plan = load_plan(root, args.plan_id)
    enforce_settings(plan)
    if plan.get('block_size'):
        raise ValueError('Use the approved offset-based block protocol instead of a fixed subset')
    if plan['status'] != 'ready' or remaining(root) == 0:
        raise ValueError('An approved, in-budget plan is required')
    source = root / relative_output(root, args.input)
    target = root / relative_output(root, args.output)
    if source.stat().st_size > 100 * MIB:
        raise ValueError('Use a versioned index or streaming sampler for files over 100 MiB')
    groups = {}
    with source.open(encoding='utf-8') as stream:
        for index, line in enumerate(stream):
            row = json.loads(line)
            if args.stratum and (not isinstance(row, dict) or args.stratum not in row):
                raise ValueError('Missing stratum field')
            key = json.dumps(row[args.stratum], sort_keys=True) if args.stratum else ''
            groups.setdefault(key, []).append(index)
    count = plan['planned_samples']
    if sum(map(len, groups.values())) != plan['samples'] or count < len(groups):
        raise ValueError('Source count changed or not enough samples to cover every stratum')
    rng = random.Random(plan['seed'])
    chosen = set()
    rest = []
    for group in groups.values():
        rng.shuffle(group)
        chosen.add(group[0])
        rest.extend((position / len(group), rng.random(), index) for position, index in enumerate(group[1:], 1))
    chosen.update(item[2] for item in sorted(rest)[:count - len(chosen)])
    target.parent.mkdir(parents=True, exist_ok=True)
    with source.open(encoding='utf-8') as stream, target.open('x', encoding='utf-8') as output:
        for index, line in enumerate(stream):
            if index in chosen:
                output.write(line)
    result = dict(plan_id=args.plan_id, input=args.input, output=args.output, count=count, seed=plan['seed'],
                  stratum=args.stratum, source_sha256=executor.fingerprint(source), sha256=executor.fingerprint(target))
    write_json(root / STATE / 'plans' / (args.plan_id + '.sample.json'), result)
    print(json.dumps(result))
    return 0


def training_checkpoint(root, args, plan, info):
    checkpoint = relative_output(root,args.checkpoint)
    if (plan['evidence_kind'] != 'training' or not plan.get('training_inputs') or checkpoint not in args.artifact
            or (root/checkpoint).exists() or not {'@checkpoint','@resume'}.issubset(args.command)):
        raise ValueError('Training resume needs versioned --cost-input, a new declared checkpoint, @checkpoint and @resume')
    if inputs(root,plan['cost_input']) != plan['training_inputs']:
        raise ValueError('Training inputs changed; replan before resuming')
    signature = digest([plan['plan_id'],plan['training_inputs'],args.command])
    info.update(checkpoint=checkpoint,training_signature=signature)
    for run in reversed(records(root/STATE/'runs.jsonl')):
        if run.get('training_signature') != signature:
            continue
        if run.get('returncode') == 0:
            break
        name = run['checkpoint']
        if run['executor'] == 'opensandbox':
            name = f"outputs/{run['run_id']}/partial/{name}"
            checksum = run['remote'].get('partial',{}).get(name)
        else:
            checksum = next((item.get('sha256') for item in run['artifacts'] if item['path']==name),None)
        if not checksum:
            continue
        path = root / relative_output(root,name)
        if not path.is_file() or path.resolve() != path or executor.fingerprint(path) != checksum:
            raise ValueError('Checkpoint changed or missing; cannot resume')
        if run['executor'] != 'local' and args.runner.spec['inputs'].get(name) != checksum:
            raise ValueError('Approve --upload for the recovered checkpoint: '+name)
        info['resumed_from'] = run['run_id']
        return {'@checkpoint':checkpoint,'@resume':name}
    return {'@checkpoint':checkpoint,'@resume':'none'}


def check_versions(root, versioned):
    if versioned and inputs(root, [item['path'] for item in versioned]) != versioned:
        raise ValueError('PILOT_STALE: Pilot inputs changed; recalibrate before planning or execution')


def reuse_phase(root, args, info, plan):
    source, _, name = args.reuse_phase.partition(':')
    run = run_record(root, source)
    phase = run.get('phases', {}).get(name, {})
    path = phase.get('artifact')
    if (run.get('plan_id') != plan['plan_id'] or run.get('phases_invalid') or run.get('settings_invalid') or run.get('settings_mismatch')
            or run.get('environment_sha256') != info.get('environment_sha256') or not path or path in args.artifact or path not in args.command
            or (args.runner.name != 'local' and path not in args.upload) or not info.get('versioned_inputs')
            or info['versioned_inputs'] != run.get('versioned_inputs') or executor.fingerprint(root / relative_output(root,path)) != phase.get('sha256')):
        raise ValueError('Reuse requires an unchanged phase artifact as an explicit input, same plan, versioned code and environment')
    info['reused_phase'] = dict(run_id=source, name=name, path=path, sha256=phase['sha256'])


def bind_results(root, command, dependencies, history):
    sources = []
    for index,token in enumerate(command):
        if not token.startswith('@result:'):
            continue
        parts = token.split(':')
        if len(parts)!=4 or parts[1] not in dependencies or index==0:
            raise ValueError('Use @result:PREREQUISITE:artifact.json:key as a numeric argument')
        _,goal,name,key = parts
        route = dependencies[goal]
        producer = next((row for row in reversed(history) if row.get('plan_id')==route['plan_id']),None)
        output = route.get('goal_outputs',{}).get(goal)
        if output and (output['path']!=name or output.get('key') and output['key']!=key):
            raise ValueError('Use the declared upstream output and metric for '+goal)
        if not producer or not portfolio.completed(producer):
            raise ValueError('WAITING_DEPENDENCY: no complete upstream run for '+goal)
        artifact = next((item for item in producer['artifacts'] if item['path']==name),None)
        path = root / relative_output(root,name)
        if (not artifact or path.suffix.lower()!='.json' or path.resolve()!=path or not path.is_file()
                or path.stat().st_size>2*1024**2 or executor.fingerprint(path)!=artifact.get('sha256')):
            raise ValueError('WAITING_DEPENDENCY: missing or changed upstream JSON')
        data = read_json(path,{})
        value = data.get(key) if isinstance(data,dict) else None
        if type(value) not in (int,float) or not math.isfinite(value):
            raise ValueError('WAITING_DEPENDENCY: expected a finite scalar; do not substitute a paper value')
        command[index] = str(value)
        sources.append(dict(goal=goal,plan=route['plan_id'],run=producer['run_id'],path=name,
                            sha256=artifact['sha256'],key=key,value=value))
    return sources


def apply_bindings(command,bindings):
    for name,reference in bindings.items():
        token = '@input:'+name
        if token not in command and reference not in command:
            raise ValueError('WAITING_DEPENDENCY: pass '+token+' instead of a literal or default')
        command[:] = [reference if item==token else item for item in command]
    if any(token.startswith('@input:') for token in command):
        raise ValueError('Unknown input binding; check claim --bind-result')


def bind_dataset(root,plan,runner,info):
    expected = plan.get('dataset_inputs')
    if not expected:
        return
    if executor.dataset_inputs(root,plan['input_list']) != expected:
        raise ValueError('Dataset list or content changed; review and replan before running')
    info['dataset_digest'] = digest(expected)
    if runner.name=='local':
        return
    staged = {name:checksum for name,checksum in expected.items() if runner.spec['inputs'].get(name)!=checksum}
    if not staged:
        return
    if runner.name!='ssh' or any(name in runner.spec['inputs'] for name in staged):
        raise ValueError('Explicitly upload each planned dataset input with matching content')
    known = {}
    for row in records(root/STATE/'runs.jsonl'):
        remote = row.get('remote',{})
        if remote.get('target')==runner.spec['target'] and remote.get('state')=='finished':
            known.update(remote.get('inputs',{}))
    if any(known.get(name)!=checksum for name,checksum in staged.items()) or (
            os.getenv('PAPEREXEC_STUDIO_ORIGIN') and executor.upload_access(root,staged,target=runner.spec['target'])):
        raise ValueError('Missing or unapproved staged inputs; review the data list and explicitly upload missing files')
    runner.spec['staged_inputs'] = staged


def prepare_run(root, args):
    from .experiment_spec import preflight
    from paperexec.cli import _append_jsonl
    claims = {row['id']: row for row in records(root / STATE / 'claims.jsonl')}
    if any(claims.get(key, {}).get('parent_claim') for key in args.claim):
        raise ValueError('Specify the original claim and --plan, not a derived claim')
    deadline, _ = constraints(root)
    info = {}
    if getattr(args,'spec_digest',None):
        info['spec_sha256'] = args.spec_digest
    if args.runner.name=='ssh':
        info['ssh_target'] = args.runner.spec['target']
    if (args.pilot_input or args.work_unit) and not args.pilot_samples or args.reuse_phase and not args.plan_id:
        raise ValueError('Pilot inputs/units require a Pilot; phase reuse requires a formal plan')
    if not args.background:
        from paperexec.job_worker import process_identity
        from datetime import datetime, timezone
        info.update(foreground_pid=os.getpid(), foreground_identity=process_identity(os.getpid()),
                    foreground_start=datetime.now(timezone.utc).isoformat())
    if getattr(args, 'probe', False) and not args.timeout:
        args.timeout = 10
    if args.explore and (not args.claim or args.plan_id or args.pilot_samples or args.setup or getattr(args,'probe',False)):
        raise ValueError('Use --explore with one or more original --claim IDs, without setup/probe/Pilot/plan')
    if args.question or args.stop_when:
        if not args.explore or not args.question or not args.stop_when:
            raise ValueError('Use --question and --stop-when together with --explore')
        info['exploration'] = dict(question=experiment_settings.label(args.question,500),stop_when=experiment_settings.label(args.stop_when,500))
    if args.predictions and not (args.plan_id or args.pilot_samples):
        raise ValueError('--predictions requires a planned run or Pilot')
    if args.checkpoint and not args.plan_id:
        raise ValueError('A training checkpoint requires a plan')
    if args.resume_blocks and not args.plan_id:
        raise ValueError('Block resume requires a plan')
    setup = getattr(args, 'setup', False)
    if not setup and args.runner.name=='ssh':
        info['implementation'] = [dict(path=name,sha256=digest_value) for name,digest_value in sorted(args.runner.spec['inputs'].items())
                                  if Path(name).suffix.lower() in ('.py','.r','.jl','.sh','.toml','.yaml','.yml','.cfg')]
    for claim in args.claim:
        active = current(root).get(claim)
        selection = load_plan(root, active) if active else {}
        preview = read_json(root / STATE / 'plans/preflight.json', {})
        if not args.plan_id and preview.get('claim') == claim and preview.get('created_at',0) > selection.get('created_at',0):
            selection = preview
        missing = missing_inputs(root,claim,selection.get('requirements'),selection.get('input_hashes'))
        if missing:
            raise ValueError('Required materials are missing or changed; verify and replan: '+', '.join(missing))
        if args.pilot_samples and selection.get('sample_basis') == 'verified_rows' and args.pilot_samples > selection['samples']:
            raise ValueError('Pilot exceeds the verified split size')
    if os.getenv('PAPEREXEC_STUDIO_ORIGIN') and os.getenv('PAPEREXEC_COMPUTE_SECONDS') is not None:
        command = args.command[1:] if args.command[:1] == ['--'] else args.command
        if setup:
            installer = command
            if installer and task_environment.python_command(installer[0]) and installer[1:2] == ['-m']:
                installer = installer[2:]
            if not args.restore_env and installer[:2] not in (['pip', 'install'], ['pip3', 'install'], ['uv', 'sync']) and installer[:3] != ['uv','pip','install']:
                raise ValueError('Studio setup requires a tokenized dependency installer, e.g. -- python -m pip install -r requirements.txt')
        elif not (args.plan_id or args.pilot_samples or getattr(args,'probe',False) or args.claim):
            raise ValueError('Unclassified Studio run: use materials analyze/acquire for inputs, --probe for diagnostics, --setup for dependencies, or a claim with a Pilot/plan')
    if setup and (args.claim or args.plan_id or args.pilot_samples or getattr(args, 'probe', False)):
        raise ValueError('Setup must not claim experimental evidence')
    task_environment.prepare(root, args, info)
    if not setup and not getattr(args, 'probe', False) and os.getenv('PAPEREXEC_COMPUTE_SECONDS') is not None:
        os.environ['PAPEREXEC_METER'] = '1'
        left = compute.remaining(root)
        if left is not None:
            if left < 1:
                if compute.summary(root,compute.limit())['reserved']:
                    raise ValueError('WAITING_RESERVATION: wait for active experiments to settle; do not replan or increase the budget')
                raise ValueError('实验预算已用完，请汇总已有结果或增加总预算')
            args.timeout = min(args.timeout or math.ceil(left), math.ceil(left))
            info['compute_remaining'] = left
    if setup:
        info.update(scope='setup')
        spent = sum(row.get('duration_seconds', 0) for row in records(root / STATE / 'runs.jsonl') if row.get('scope') == 'setup')
        remaining_setup = math.floor(1800 - spent)
        if remaining_setup <= 0:
            raise ValueError('Dependency setup allowance exhausted; inspect the environment before retrying')
        args.timeout = min(args.timeout or 900, 900, remaining_setup)
    elif args.explore:
        for ident in args.claim:
            require_claim(root, ident)
        info.update(scope='explore', exploration_claims=args.claim, parent_claim=args.claim[0])
        if getattr(args,'mve_metrics',None):
            goal = claims[args.claim[0]]
            apply_bindings(args.command,goal.get('result_bindings',{}))
            if any(token.startswith('@result:') for token in args.command):
                routes = {key:load_plan(root,ident) for key,ident in current(root).items() if key in goal.get('depends_on',[])}
                info['upstream_results'] = bind_results(root,args.command,routes,records(root/STATE/'runs.jsonl'))
            preflight(root,args,None,info)
            info.update(mve_metrics=args.mve_metrics,planned_samples=args.declared_workload['samples'],
                        sample_tracking=outcomes.tracking(root,args))
        args.claim = []
    elif args.pilot_samples or getattr(args, 'probe', False):
        if args.plan_id or (args.pilot_samples and (len(args.claim) != 1 or getattr(args, 'probe', False))):
            raise ValueError('Pilot needs one original claim and cannot be a probe or formal run')
        if args.pilot_samples:
            require_claim(root, args.claim[0])
            goal = claims[args.claim[0]]
            apply_bindings(args.command,goal.get('result_bindings',{}))
            if any(item.startswith('@result:') for item in args.command):
                routes = {key:load_plan(root,ident) for key,ident in current(root).items() if key in goal.get('depends_on',[])}
                info['upstream_results'] = bind_results(root,args.command,routes,records(root/STATE/'runs.jsonl'))
            info.update(scope='pilot', parent_claim=args.claim[0], pilot_samples=args.pilot_samples)
            command = args.command[1:] if args.command[:1] == ['--'] else args.command
            scripts = [token for token in command if token.endswith('.py') and not Path(token).is_absolute() and (root/token).is_file()]
            modules = [item['path'] for item in info.get('implementation',[])]
            info['pilot_inputs'] = inputs(root, [*args.pilot_input, *scripts, *modules])
            info['work_unit'] = experiment_settings.label(args.work_unit or 'samples',32)
            if info['work_unit']=='fixed':
                raise ValueError('Fixed work is not a sampled Pilot')
            budget = compute.pilot_budget(root)
            if not budget['cap']:
                raise ValueError('Pilot 校准额度已用完，请使用已有测量或明确标注的估算，不要重复试跑')
            args.timeout = min(args.timeout or budget['cap'], budget['cap'])
            info.update(planned_samples=args.pilot_samples, sample_tracking=outcomes.tracking(root, args), pilot_budget=budget)
            args.claim = []
        else:
            info.update(scope='probe')
    elif args.plan_id:
        plan = load_plan(root, args.plan_id)
        enforce_settings(plan)
        bind_dataset(root,plan,args.runner,info)
        preflight(root,args,plan,info)
        dependencies = plan.get('depends_on', [])
        apply_bindings(args.command,plan.get('result_bindings',{}))
        if plan.get('primary_samples'):
            info.update(primary_samples=plan['primary_samples'],auxiliary_samples=plan['auxiliary_samples'])
        if dependencies or any(token.startswith('@result:') for token in args.command):
            routes = {goal:load_plan(root, ident) for goal,ident in current(root).items() if goal in dependencies}
            history = records(root / STATE / 'runs.jsonl')
            waiting = portfolio.prerequisites(plan, routes, history, root)
            if waiting:
                raise ValueError('WAITING_DEPENDENCY: complete and preserve prerequisites: '+', '.join(waiting))
            info['upstream_results'] = bind_results(root,args.command,routes,history)
        check_versions(root, plan.get('pilot_inputs'))
        if 'pilot_environment' in plan and plan['pilot_environment'] != info.get('environment_sha256'):
            raise ValueError('PILOT_STALE: Pilot environment changed; recalibrate')
        if plan.get('work_unit')=='fixed' and args.predictions:
            raise ValueError('Fixed workloads are verified by fresh artifacts, not per-sample predictions')
        info['work_unit'] = plan.get('work_unit','samples')
        info['versioned_inputs'] = inputs(root, plan.get('cost_input', []) + [item['path'] for item in plan.get('pilot_inputs', [])])
        if args.reuse_phase:
            reuse_phase(root, args, info, plan)
        if os.getenv('PAPEREXEC_PLAN_DIGEST') and digest(plan) != os.environ['PAPEREXEC_PLAN_DIGEST']:
            raise ValueError('Scheduled plan changed; preview again')
        if 'compute_remaining' in info:
            if not plan.get('block_size') and info['compute_remaining'] < (plan['estimated_compute_seconds'] or 0):
                raise ValueError('剩余实验预算不足，请重新规划或汇总已有结果')
            if plan.get('block_size'):
                active = compute.summary(root, compute.limit())['active']
                reserved = {read_json(root / STATE / 'runs' / rid / 'execution-info.json', {}).get('plan_id') for rid in active}
                others = [load_plan(root, ident) for ident in dict.fromkeys(current(root).values()) if ident != args.plan_id and ident not in reserved]
                reserve = portfolio.pending_seconds(others, records(root / STATE / 'runs.jsonl'))
                available = math.floor(info['compute_remaining'] - reserve)
                if available < 1:
                    raise ValueError('剩余预算已预留给其他待执行计划，请先核对任务计划')
                args.timeout = min(args.timeout or available, available)
                info['other_plan_reserve'] = reserve
                if not deadline and args.runner.name == 'local':
                    deadline = time.time() + available
        if os.getenv('PAPEREXEC_DEADLINE') and not plan['deadline']:
            raise ValueError('Budget changed: make a new plan')
        if sorted(args.claim) != sorted(portfolio.goals(plan)) or plan['status'] != 'ready' or plan['executor'] != args.runner.name:
            raise ValueError('Plan not ready, wrong claim, strategy or executor; check the current proposal')
        if plan.get('goal_outputs'):
            if any(output['path'] not in args.artifact for output in plan['goal_outputs'].values()):
                raise ValueError('Declare every planned goal output with --artifact')
            info['goal_outputs'] = plan['goal_outputs']
        if args.runner.name != 'local' and not args.timeout and (plan.get('estimated_compute_seconds') or 0)>1800:
            raise ValueError('预计计算超过沙盒默认单次上限，请先确认更长的 --timeout 或重新规划')
        if plan['deadline']:
            deadline = min(deadline or plan['deadline'], plan['deadline']) - plan['reserve_seconds']
            if not plan.get('block_size') and deadline - time.time() < (plan['estimated_compute_seconds'] or 0):
                raise ValueError('Insufficient remaining time; create a smaller plan or defer')
        if not args.artifact:
            raise ValueError('Planned runs must declare --artifact for verification')
        if plan.get('cost_key'):
            from argparse import Namespace
            if outcomes.cost_key(root, Namespace(**plan), plan['resources']) != plan['cost_key']:
                raise ValueError('Cost profile inputs changed; replan')
        info.update(sample_tracking=outcomes.tracking(root, args), cost_key=plan.get('cost_key'))
        if plan.get('phase_seconds'):
            info['phase_seconds'] = plan['phase_seconds']
            os.environ['REPRO_PHASE_SECONDS'] = json.dumps(plan['phase_seconds'])
        if plan.get('settings'):
            info['settings'] = plan['settings']
        values = {'@seed': str(plan['seed'])}
        if args.checkpoint:
            values.update(training_checkpoint(root,args,plan,info))
        for key, token in [('planned_epochs', '@epochs'), ('planned_batch', '@batch')]:
            if plan.get(key):
                if token not in args.command:
                    raise ValueError('Pass the planned parameter as ' + token)
                values[token] = str(plan[key])
        if plan.get('block_size'):
            output = info['sample_tracking']['predictions']
            if (not output or args.artifact != [output] or (root / output).exists() or not (deadline or info.get('compute_remaining'))
                    or not {'@offset', '@samples', '@seed', '@output'}.issubset(args.command)):
                raise ValueError('Blocks need one new --artifact/--predictions and @offset @samples @seed @output')
            if inputs(root, plan['cost_input']) != plan['block_inputs']:
                raise ValueError('Block inputs changed; replan')
            info.update(adaptive_max=plan['adaptive_max'], minimum=plan['minimum'], cost_key=None)
        elif args.resume_blocks:
            raise ValueError('Use --resume-blocks only with a block plan')
        else:
            values['@samples'] = str(plan['planned_samples'])
        child = plan['execution_claim']
        if plan['scope'] == 'reduced':
            if child in claims and claims[child].get('plan_id') != plan['plan_id']:
                raise ValueError('Derived claim ID already exists; replan with a new ID')
            sample = read_json(root / STATE / 'plans' / (args.plan_id + '.sample.json'), {})
            if plan['planned_samples'] < plan['samples'] and '@samples' not in args.command:
                if not sample or sample['output'] not in args.command:
                    raise ValueError('Pass @samples to the sample limit argument or use the registered sample file')
                path = root / relative_output(root, sample['output'])
                if executor.fingerprint(path) != sample['sha256']:
                    raise ValueError('Sample changed; regenerate it')
                if args.runner.name != 'local' and sample['output'] not in args.upload:
                    raise ValueError('Upload the registered sample to the remote run')
            if child not in claims:
                label = {'substitute':'替代方案','adjusted':'参数调整'}.get(plan.get('settings',{}).get('alignment'),'减量')
                _append_jsonl(root / STATE / 'claims.jsonl', dict(id=child, parent_claim=plan['claim'],
                    description=f"{label} {plan['planned_samples']}/{plan['samples']} · {claims[plan['claim']]['description']}",
                    type=claims[plan['claim']]['type'], importance='supporting', status='pending', plan_id=args.plan_id))
            args.claim = [child]
        args.command = [values.get(token, token) for token in args.command]
        if plan.get('block_size') and args.runner.name == 'opensandbox':
            if args.resume_blocks or not set(plan['cost_input']).issubset(args.runner.spec['inputs']):
                raise ValueError('Remote blocks require uploaded versioned inputs; --resume-blocks is local only')
            args.runner.spec['blocks'] = {key:plan[key] for key in ('block_size','adaptive_max','minimum','rate','methods')}
        elif plan.get('block_size'):
            cutoff = min(deadline, time.time() + args.timeout) if args.timeout else deadline
            command = args.command[1:] if args.command[:1] == ['--'] else args.command
            args.command = [sys.executable, '-I', str(Path(__file__).with_name('blocks.py')), plan['plan_id'],
                            digest(plan), output, str(cutoff), 'resume' if args.resume_blocks else 'new', *command]
        info.update(planned_epochs=plan.get('planned_epochs'), planned_batch=plan.get('planned_batch'))
        info.update({key: plan[key] for key in ('plan_id', 'scope', 'original_samples', 'planned_samples', 'seed', 'evidence_kind')})
        info['parent_claim'] = plan['claim']
    elif set(args.claim) & set(current(root)) or (args.claim and os.getenv('PAPEREXEC_STRATEGY')):
        raise ValueError('Create or select a plan for this claim before a formal run')
    if deadline is not None:
        seconds = int(deadline - time.time())
        if seconds <= 0:
            raise ValueError('Task budget exhausted; verify and archive existing evidence')
        args.timeout = min(args.timeout or seconds, seconds)
        info['deadline'] = deadline
        os.environ['REPRO_BUDGET_DEADLINE'] = str(deadline)
    args.execution_info = info


def workload_review(root,run):
    plan = load_plan(root,run['plan_id'])
    latest = next((row for row in reversed(records(root/STATE/'runs.jsonl')) if row.get('plan_id')==run['plan_id']),None)
    if latest!=run or sorted(run.get('claim_ids',[]))!=sorted(portfolio.goals(plan)):
        raise ValueError('Only the latest recorded run for the current original goal can be reviewed')
    if run.get('environment_sha256') and task_environment.binding(root,run['executor']).get('sha256')!=run['environment_sha256']:
        raise ValueError('Task environment changed; cannot reconcile')
    completion = run.get('completion',{})
    if (run.get('scope')!='full' or run.get('returncode')!=0 or run.get('cancelled') or run.get('timed_out')
            or run.get('settings_mismatch') or run.get('settings_invalid') or completion.get('status')!='overrun'
            or completion.get('source')!='summary' or completion.get('processed')!=completion.get('valid')
            or plan.get('scale_policy',{}).get('mode')!='auto' or plan.get('strategy')!='auto'
            or plan.get('evidence_kind')!='recompute' or plan.get('sample_file') or plan.get('population')
            or plan.get('target_samples') or plan.get('block_size') or plan.get('primary_samples') or plan.get('approved')
            or plan.get('scope')!='full' or plan.get('planned_samples')!=run.get('planned_samples')):
        raise ValueError('Only unrestricted full recomputations with separately evidenced auxiliary work can be reviewed')
    check_versions(root,run.get('implementation'))
    check_versions(root,run.get('versioned_inputs'))
    if any(missing_inputs(root,goal,plan.get('requirements'),plan.get('input_hashes')) for goal in portfolio.goals(plan)):
        raise ValueError('Inputs changed; cannot reconcile')
    for item in run['artifacts']:
        path = root/relative_output(root,item['path'])
        if not path.is_file() or path.resolve()!=path or executor.fingerprint(path)!=item.get('sha256'):
            raise ValueError('Evidence changed; cannot reconcile')
    summary = read_json(root/relative_output(root,completion['path']),{})
    primary,auxiliary = summary.get('primary_samples'),summary.get('auxiliary_samples')
    if (type(primary)!=int or type(auxiliary)!=int or primary!=plan['planned_samples'] or auxiliary<=0
            or primary+auxiliary!=completion['valid']):
        raise ValueError('Original summary must separately attest primary_samples and auxiliary_samples')
    plan_digest = executor.fingerprint(root/STATE/'plans'/(run['plan_id']+'.json'))
    return dict(run_id=run['run_id'],plan_id=run['plan_id'],primary=primary,auxiliary=auxiliary,
                evidence=completion['path'],digest=digest([run,plan_digest,primary,auxiliary]))


def review_run(args):
    root = Path(args.workspace)
    record = run_record(root,args.run_id)
    if not record.get('plan_id'):
        raise ValueError('Only a formal run can be reviewed')
    review = workload_review(root,record)
    if args.confirm:
        if os.getenv('PAPEREXEC_STUDIO_ORIGIN') or args.confirm!=review['digest']:
            raise ValueError('Requires explicit owner confirmation of this review outside Studio')
        write_json(root/STATE/'runs'/args.run_id/'workload-review.json',review)
    print(json.dumps(dict(review,confirmed=bool(args.confirm))))
    return 0


def guard_evidence(root, args):
    name = getattr(args, 'path', None) or getattr(args, 'evidence', '') or ''
    name = re.sub(':[0-9]+$', '', name)
    path = (root / name).resolve()
    runs = records(root / STATE / 'runs.jsonl')
    producer = next((run for run in reversed(runs) if any((root / item['path']).resolve() == path
                    for item in run.get('artifacts', []) if item.get('exists'))), None)
    claim = next((item for item in records(root / STATE / 'claims.jsonl') if item['id'] == args.claim), {})
    if producer and producer.get('scope') in ('pilot', 'probe', 'repair', 'setup', 'explore'):
        raise ValueError('Pilot/probe artifacts are not formal verification evidence')
    if producer and producer.get('scope') == 'reduced' and args.claim not in producer['claim_ids']:
        raise ValueError('Reduced evidence cannot validate the original claim')
    if args.claim in current(root) or claim.get('parent_claim') or (producer and producer.get('plan_id')):
        required = 'reduced' if claim.get('parent_claim') else 'full'
        if (not producer or args.claim not in producer['claim_ids'] or producer.get('scope') != required
                or producer.get('returncode') != 0 or not path.is_file()):
            raise ValueError('Verification requires the matching successful planned run and its declared artifact')
        completion = producer.get('completion', {})
        if producer.get('plan_id') != current(root).get(claim.get('parent_claim') or args.claim):
            raise ValueError('Evidence belongs to a different or superseded plan')
        output = producer.get('goal_outputs', {}).get(args.claim)
        if output:
            if path != root / output['path'] or not producer.get('goal_validity', {}).get(args.claim):
                raise ValueError('Use the fresh planned artifact for this goal')
            if output.get('key') and getattr(args, 'actual', None) is None:
                raise ValueError('Verify the declared numeric key with verify-number')
        for source in producer.get('upstream_results',[]):
            upstream = root / relative_output(root,source['path'])
            if (current(root).get(source['goal'])!=source['plan'] or not upstream.is_file()
                    or upstream.resolve()!=upstream or executor.fingerprint(upstream)!=source['sha256']):
                raise ValueError('Upstream result changed; review the dependency and replan')
        if producer.get('settings_mismatch') or producer.get('settings_invalid'):
            raise ValueError('Reported settings differ from the plan or conflict; review and replan before verification')
        for source in producer.get('settings_sources',[]):
            record = next(item for item in producer['artifacts'] if item['path']==source)
            if executor.fingerprint(root / relative_output(root,source))!=record['sha256']:
                raise ValueError('Experiment settings evidence changed')
        if completion.get('status') == 'unknown' and producer.get('planned_samples', 1) > 1 and getattr(args, 'deliver_key', None):
            raise ValueError('Cannot deliver an original metric without sample accounting')
        review = None
        if completion.get('status')=='overrun':
            review = read_json(root/STATE/'runs'/producer['run_id']/'workload-review.json',{})
            if not review or review!=workload_review(root,producer):
                raise ValueError('Sample evidence outside the approved scope; inspect review-run before repeating')
        elif not (output and completion.get('reason') == 'goal_outputs') and completion.get('status') not in (None, 'complete', 'unknown'):
            raise ValueError('Sample evidence is incomplete, inconsistent or outside the approved scope')
        if completion.get('source') in ('summary', 'predictions'):
            source = completion['path']
            original = next(item for item in producer['artifacts'] if item['path'] == source)
            if executor.fingerprint(root / relative_output(root, source)) != original['sha256']:
                raise ValueError('Sample accounting evidence changed')
        artifact = next(item for item in producer['artifacts'] if (root / item['path']).resolve() == path)
        if not artifact.get('sha256') or executor.fingerprint(path) != artifact['sha256']:
            raise ValueError('Planned verification requires unchanged, hashable evidence')
        if output and output.get('key') and float(args.actual) != read_json(path, {}).get(output['key']):
            raise ValueError('Actual value must match the planned JSON key')
        args.plan_evidence = {key: producer[key] for key in ('plan_id', 'run_id', 'scope')}
        args.plan_evidence['artifact_sha256'] = artifact['sha256']
        if review:
            args.plan_evidence['workload_review'] = review
        if required == 'reduced' and getattr(args, 'deliver_key', None):
            raise ValueError('Do not deliver reduced evidence as the original metric')
    if args.subcommand=='verify-number':
        if claim.get('parent_claim'):
            claim = next(item for item in records(root/STATE/'claims.jsonl') if item['id']==claim['parent_claim'])
        experiment_settings.apply_criterion(args,claim)
