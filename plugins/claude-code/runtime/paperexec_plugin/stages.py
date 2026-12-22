"""Summarize recorded scientific evidence for both the CLI and Studio."""
from datetime import datetime
from pathlib import Path
import re
from .portfolio import goals


REPORTS = {
    'contract': 'reports/01-task-contract.md',
    'map': 'reports/02-repository-map.md',
    'experiment': 'reports/03-experiments.md',
    'verify': 'reports/04-verification.md',
}
FINAL = 'reproduction-report.md'
DISCLAIMER = '仅汇总工作区记录。自检通过不等于独立验证论文结论。'
SCOPES = {'full':'全量复现', 'reduced':'减量复现', 'probe':'流程验证', 'pilot':'流程验证（试运行）', 'repair':'修复验证'}


def report_key(name):
    canonical = re.sub(r'\.[0-9a-f]{12}\.md$', '.md', name)
    return next((key for key, path in REPORTS.items() if path == canonical), None)


def source(details):
    return Path(re.sub(r':\d+$', '', details.get('evidence') or details.get('path') or '')).as_posix()


def run_status(run):
    if run.get('cancelled'):
        return '已终止'
    if run.get('timed_out'):
        return '超时'
    if run.get('returncode') is None:
        return {'pending': '已退出，待归档', 'running': '运行中'}.get(run.get('status'), '状态未知')
    return '正常退出' if run['returncode'] == 0 else f"退出码 {run['returncode']}"


def artifact_status(item, files):
    if isinstance(item, str):
        item = {'path': item}
    if item.get('exists') is False:
        return '运行结束时未生成'
    if item.get('kind') == 'directory':
        return '目录'
    if item['path'] not in files:
        return '当前不可用'
    if not files[item['path']] or item.get('size_bytes') == 0:
        return '文件为空'
    return '已采集'


def experiment_label(record):
    settings = record.get('settings', {})
    change = {'substitute':'替代方案', 'adjusted':'参数调整'}.get(settings.get('alignment'))
    if change:
        return change + (' · 全量样本' if settings.get('sample_scope') == 'full' else ' · 减量样本')
    return SCOPES.get(record['scope'], record['scope'])


def compare(claim, checks, run, files):
    if run and (run.get('settings_invalid') or run.get('settings_mismatch')):
        return '参数待核对'
    if run and run.get('scope') in ('probe', 'pilot'):
        return '仅流程检查'
    if run and run.get('scope') == 'reduced' and not claim.get('parent_claim'):
        return '减量证据不适用'
    latest = {}
    for check in checks:
        details = check['details']
        key = details.get('path') if check['kind'] == 'file' else check.get('metric') or details.get('expected')
        latest[check['kind'], key] = check
    if not latest:
        if not run:
            return '未开始'
        return '待验证' if run_status(run) == '正常退出' else run_status(run)
    if run and (run_status(run) != '正常退出' or any(
            check.get('created_at', '') < run.get('finished_at', '') for check in latest.values())):
        return '新实验待复核'
    failures = [check for check in latest.values() if not check.get('passed')]
    if failures and (not claim.get('parent_claim') or not run or any(check['kind'] != 'number' for check in failures)):
        return '未通过'
    numbers = [check['details'] for check in latest.values() if check['kind'] == 'number']
    metrics = claim.get('metrics', {})
    if not numbers and (claim['type'] in ('scalar', 'range') or metrics):
        return '缺少数值核查'
    if any(not files.get(source(check['details'])) for check in latest.values()):
        return '证据不可用或为空'
    if any(item.get('evidence_precheck') != 'verified' for item in numbers):
        return '证据待确认'
    if metrics:
        named = {check.get('metric'):check['details'] for check in latest.values() if check['kind']=='number'}
        for name,value in metrics.items():
            check = named.get(name) or (named.get(None) if len(metrics)==len(numbers)==1 else None)
            if not check:
                return '缺少数值核查'
            try:
                if float(value)!=check.get('expected'):
                    return '参考值待核对'
            except (TypeError,ValueError):
                return '参考值待核对'
    if any(check.get('tolerance_source')=='posthoc' for check in latest.values()):
        return '事后容差，仅供比较'
    if run and run.get('plan_id') and any(check.get('run_id') != run['run_id'] for check in latest.values()):
        return '计划证据待复核'
    if run and run.get('planned_samples', 1) > 1 and run.get('completion', {}).get('status') not in (None, 'complete'):
        return '指标已核查，样本量未确认'
    if claim.get('parent_claim'):
        if not run:
            return '待验证'
        if failures:
            return '与参考值有差异'
        return {'substitute':'替代方案验证通过','adjusted':'调整方案验证通过'}.get(run.get('settings',{}).get('alignment'),'减量验证通过')
    return '自检通过' if numbers else '文件自检通过'


def check_line(check):
    details = check['details']
    result = '通过' if check['passed'] else '未通过'
    if check['kind'] == 'file':
        return f"文件自检{result}：{details.get('path')}（{details.get('size_bytes', '—')} B）"

    def number(key):
        value = details.get(key)
        return f'{value:.10g}' if isinstance(value, (int, float)) else '—'

    metric = check.get('metric') or '数值'
    criterion = {'preregistered':'预登记','posthoc':'事后指定','exact':'精确匹配'}.get(check.get('tolerance_source'),'未标明')
    return (f"{metric}自检{result}：参考 {number('expected')}，实测 {number('actual')}，"
            f"绝对差 {number('absolute_difference')}，容差 {number('effective_tolerance')}（{criterion}）；"
            f"证据 {details.get('evidence') or '未提供'}，预检 {details.get('evidence_precheck') or '未执行'}")


def preparation_status(data, mapped, originals):
    plans = data.get('plans', [])
    preview = data.get('preflight')
    if preview and not any(plan['claim']==preview.get('claim') and plan.get('created_at',0)>=preview.get('created_at',0) for plan in plans):
        plans = [*plans,preview]
    routes = {goal for plan in plans if plan.get('requirements') for goal in goals(plan)}
    needed = {name for row in data['mappings'] if row.get('claim_id') not in routes
              for key in ('code','configs','data') for name in row.get(key,[])}
    inventory = [member for item in data.get('materials',[]) for member in item.get('members') or [item]]
    missing = [row for row in inventory if (row.get('required') or row['path'] in needed) and row.get('status')!='ready']
    if missing or data.get('waiting') or any(plan['status']=='needs_download' for plan in plans):
        return '等待材料'
    if any(plan['status']=='blocked' for plan in plans):
        return '方案已停止' if any(plan.get('declined') for plan in plans) else '待调整方案'
    if any(plan['status']=='needs_approval' for plan in plans):
        return '等待确认'
    executed = {ident for run in data['runs'] if run.get('activity')=='experiment' and run_status(run)=='正常退出'
                for ident in run.get('claim_ids',[])}
    executed.update(claim['parent_claim'] for claim in data['claims'] if claim.get('parent_claim') and claim['id'] in executed)
    if originals and originals <= executed:
        return '已完成'
    setup = next((run for run in data['runs'] if run.get('scope')=='setup'),None)
    if setup and run_status(setup)!='正常退出':
        return '准备中' if setup.get('returncode') is None else '准备失败'
    if any(plan['status']=='needs_pilot' for plan in plans):
        return '需试运行'
    if any(value not in ('ready','not_configured') for value in data.get('environments',{}).values()):
        return '需检查环境'
    ready = {goal for plan in plans for goal in goals(plan) if plan['status']=='ready' and goal in mapped and
             (data.get('environments',{}).get(plan['executor'])=='ready' or any(
                 row.get('parent_claim')==plan['claim'] and row.get('scope')=='pilot' and row.get('executor')==plan['executor']
                 and run_status(row)=='正常退出' for row in data['runs']))}
    if originals and originals <= executed | ready:
        return '已完成'
    if executed or mapped or ready or setup or plans:
        return '部分完成'
    return '准备中' if data.get('materials') or data['mappings'] else '未开始'


def changed_since(report_time, rows):
    for row in rows:
        stamp = row.get('finished_at') or row.get('created_at') or row.get('started_at')
        try:
            event = datetime.fromisoformat(stamp.replace('Z','+00:00')).timestamp() if isinstance(stamp,str) else float(stamp)
            if event > report_time:
                return True
        except (ValueError,TypeError,OverflowError,OSError):
            continue
    return False


def workflow(data, diagnoses, block):
    contract, files, runs = data['contract'], data['files'], data['runs']
    claims = {claim['id']: claim for claim in data['claims']}
    originals = {key for key, claim in claims.items() if not claim.get('parent_claim')}
    count = len(originals)
    stages = []
    outputs = [Path(name).as_posix() for name in contract.get('required_outputs') or [FINAL]]
    final = next((name for name in [FINAL, *outputs] if files.get(name) and name.endswith('.md') and not report_key(name)), None)

    def stage(key, title, status, summary, lines, paths=()):
        archives = [name for name in files if report_key(name) == key]
        stages.append({'key': key, 'title': title, 'status': status, 'summary': summary, 'lines': lines,
                       'paths': list(dict.fromkeys(name for name in paths if name in files)),
                       'archives': archives, 'reportPath': REPORTS.get(key)})

    ready = contract.get('status') == 'ready'
    documents = contract.get('authoritative_documents', [])
    lines = [f"任务：{contract['objective']}"] if contract.get('objective') else []
    for label, entries in [('依据', documents), ('成功条件', contract.get('success_conditions', [])),
                           ('约束', contract.get('constraints', [])), ('约定交付', outputs)]:
        lines.extend(f'{label}：{entry}' for entry in entries)
    lines.extend(f"{ident} · {claim['type']}：{claim['description']}" for ident, claim in claims.items() if ident in originals)
    for ident, claim in claims.items():
        if ident in originals:
            lines.extend(f'{ident} · 论文参考值：{name} = {value}' for name,value in claim.get('metrics',{}).items())
            for field,label in [('definition','指标定义'),('unit','单位'),('reference','依据'),('uncertainty','待确认')]:
                if claim.get(field):
                    lines.append(f'{ident} · {label}：{claim[field]}')
    status = '已完成' if ready and count else '部分完成' if count or ready else '进行中' if data['taskId'] else '未开始'
    stage('contract', '任务理解', status, f"{'范围已确认' if ready else '范围待确认'} · {count} 个目标",
          lines, [*documents, *(name for name in files if name.lower().endswith('.pdf'))])

    mapped = set()
    lines = []
    inputs = data.get('materials', [])
    if inputs:
        available = sum(item.get('status') == 'ready' for item in inputs)
        lines.append(f'复现材料：{available}/{len(inputs)} 项已就绪（按最近校验及文件状态）。')
        lines.extend(f"材料：{item['path']} · {item.get('status', 'unknown')}" for item in inputs)
    for mapping in data['mappings']:
        ident = mapping['claim_id']
        for field, label in [('code', '代码'), ('configs', '配置'), ('data', '数据'), ('command_candidates', '候选命令'),
                             ('expected_artifacts', '预期产物'), ('open_questions', '待确认')]:
            if mapping.get(field):
                if field != 'command_candidates':
                    lines.append(f"{ident} · {label}：{'、'.join(mapping[field])}")
                if ident in claims and field in ('code', 'configs', 'data', 'command_candidates'):
                    mapped.add(ident)
    runtime = next((run['runtime'] for run in runs if run.get('runtime')), None)
    for target, state in data.get('environments',{}).items():
        lines.append(f'运行环境：{target} · {state}')
    if runtime:
        lines.append(f"最近 Harness 环境：Python {runtime.get('python', '—')} · {runtime.get('platform', '—')}")
    else:
        lines.append('尚无运行环境记录。')
    for plan in data.get('plans', []):
        unit = plan.get('work_unit','samples')
        workload = ('固定工作量' if unit=='fixed' else f"原始 {plan['samples']} · 约定 {plan.get('requested_samples',plan['samples'])} · "
                    f"计划{'样本' if unit=='samples' else unit} {plan['planned_samples']}")
        lines.append(f"{', '.join(goals(plan))} · {plan['plan_id']} · {plan['executor']} · {experiment_label(plan)} · "
                     f"{workload} · {plan['status']} · 种子 {plan['seed']}（实际完成量以产物为准）")
        if plan.get('protocol_filter'):
            lines.append(f"协议筛选：{plan['population']} → {plan['samples']} · {plan['protocol_filter']}")
        settings = plan.get('settings', {})
        for name,value in settings.get('planned',{}).items():
            if name not in ('samples','seed','epochs','batch_size'):
                lines.append(f"计划 {name}：{value} · 论文原始：{settings.get('original',{}).get(name,'—')}")
        if settings.get('reason'):
            lines.append('调整原因：' + settings['reason'])
        if plan.get('approved'):
            lines.append('已确认当前版本。' + '；'.join(plan.get('protocol_changes', [])))
        else:
            lines.extend(plan['reasons'])
        if plan.get('fixed_blocks'):
            lines.append(f"固定执行 {plan['planned_samples']} 条，不自动调整。")
        elif plan.get('adaptive_max'):
            lines.append(f"分块范围 {plan['minimum']}–{plan['adaptive_max']} · 每块最多 {plan['block_size']}")
        if plan.get('statistical_minimum'):
            lines.append(f"独立 [0,1] 均值 · 绝对误差 {plan['iid_margin']} · 置信度 {plan['confidence']} · 下限 {plan['statistical_minimum']}")
        if plan.get('planned_epochs') or plan.get('planned_batch'):
            lines.append(f"计划 Epoch {plan.get('planned_epochs') or '—'} · Batch Size {plan.get('planned_batch') or '—'}")
        if plan.get('protocol'):
            lines.append('实验协议：' + plan['protocol'])
    missing = [ident for ident in originals if ident not in mapped]
    if missing:
        lines.append('待映射：' + '、'.join(missing))
    status = preparation_status(data, mapped, originals)
    stage('map', '实验准备', status, f'{len(mapped)}/{count} 个目标已映射', lines + ['映射不代表依赖环境已验证。'],
          ['materials/manifest.json', *(item.get('preview') for item in inputs if item.get('kind') != 'paper')])

    pilots = {run.get('parent_claim') for run in runs if run.get('scope') == 'pilot' and run_status(run) == '正常退出'}
    runs = [run for run in runs if run.get('claim_ids') and run.get('scope') not in ('setup','probe','pilot','repair')]
    latest_runs = {}
    lines, artifacts = [], []
    incomplete = set()
    failed = active = cancelled = 0
    for run in runs:
        if run.get('scope') not in ('probe', 'pilot', 'repair'):
            for ident in run.get('claim_ids', []):
                latest_runs.setdefault(ident, run)
        outcome = run_status(run)
        if run.get('returncode') is None and not run.get('timed_out'):
            active += 1
        elif run.get('cancelled'):
            cancelled += 1
        elif outcome != '正常退出':
            failed += 1
        labels = ', '.join(run.get('claim_ids', [])) or '未关联目标'
        lines.append(f"{run['run_id']} · {labels} · {outcome} · {run.get('resource', 'auto')}")
        if run.get('work_unit')=='fixed':
            lines.append(f"{run.get('executor')} · 固定工作量 · {run.get('plan_id')} · 产物核对：{run.get('completion',{}).get('status','等待中')}")
        elif run.get('scope'):
            lines.append(f"{run.get('executor')} · {experiment_label(run)} · {run.get('plan_id', '非正式运行')} · "
                         f"计划样本 {run.get('planned_samples', '—')}/{run.get('original_samples', '—')}")
        lines.extend(f'产物报告值：{name} = {value}' for name,value in run.get('reported_settings',{}).items())
        if run.get('settings_invalid') or run.get('settings_mismatch'):
            lines.append('产物参数与计划不符或记录冲突，请核对后重新规划。')
            incomplete.add(run['run_id'])
        if run.get('work_unit')=='fixed' and run.get('completion',{}).get('status')!='complete':
            incomplete.add(run['run_id'])
        elif run.get('completion') and run.get('work_unit')!='fixed':
            result = run['completion']
            lines.append(f"样本核对：{result['status']} · 处理 {result.get('processed', '未知')} · 有效 {result.get('valid', '未知')} · "
                         f"失败 {result.get('failed', '未知')} · 跳过 {result.get('skipped', '未知')} · 来源 {result.get('path', '无')}")
            if result['status'] != 'complete':
                incomplete.add(run['run_id'])
        if run.get('started_at'):
            lines.append(f"开始：{run['started_at']} · 耗时：{run.get('duration_seconds', '—')} 秒")
        for label, value in [('目的', run.get('purpose')), ('错误', run.get('error_type') if outcome not in ('正常退出', '已终止') else None)]:
            if value:
                lines.append(f'{label}：{value}')
        for item in run.get('artifacts', []):
            name = item['path'] if isinstance(item, dict) else item
            artifacts.append(name)
            availability = artifact_status(item, files)
            if availability not in ('已采集', '目录'):
                incomplete.add(run['run_id'])
            lines.append(f'产物：{name}（{availability}）')
    for episode in diagnoses.values():
        lines.append(f"诊断：{episode['initial_run']} · 重试：{', '.join(episode.get('retry_runs', [])) or '暂无'}")
        for attempt in episode.get('attempts', []):
            changed = '、'.join(item['path'] for item in attempt.get('changed', []))
            lines.append(f"修复假设：{attempt['hypothesis']} · 修改：{changed or '未登记'}")
    plans = {goal:plan for plan in data.get('plans',[]) for goal in goals(plan)}
    current = {}
    for ident in originals:
        plan = plans.get(ident,{})
        run = latest_runs.get(plan['execution_claim'] if plan.get('scope')=='reduced' else ident)
        if run and (not plan or run.get('plan_id')==plan['plan_id']):
            current[ident] = run
    coverage = data.get('coverage', {})
    successful = [run for goal,run in current.items() if run_status(run)=='正常退出'
                  and run.get('goal_validity', {}).get(goal,True) and not run.get('result_error')]
    for goal,row in coverage.items():
        if row.get('candidate'):
            label = '事后关联' if row.get('associated') else '候选产物'
            lines.append(f"{goal} · {label} {row['candidate']['run']} · {row['candidate']['path']}（非正式证据）")
        elif row['required'] and not row['plan']:
            lines.append(f'{goal} · 未建立实验计划')
    successful_ids = {run['run_id'] for run in successful}
    missing_artifacts = successful_ids & incomplete
    missing_artifacts.update(row['run'] for row in coverage.values() if not row['complete'] and row['run'] in successful_ids)
    if missing_artifacts:
        lines.insert(0, '产物或样本记录未齐备：' + '、'.join(sorted(missing_artifacts)))
    if any(row.get('scope')=='pilot' and row.get('returncode') is None and not row.get('cancelled') for row in data['runs']):
        status = '试运行中'
    elif active:
        status = '进行中'
    elif not current:
        status = '试运行已完成' if pilots else '未开始'
    elif len(successful) == count and count and not missing_artifacts:
        variants = {row.get('settings',{}).get('alignment') for row in successful}
        status = ('替代实验已完成' if 'substitute' in variants else '调整实验已完成' if 'adjusted' in variants else
                  '减量实验已完成' if any(row.get('scope')=='reduced' for row in successful) else '已完成')
    elif not successful and all(row.get('cancelled') for row in current.values()):
        status = '已终止'
    elif not successful:
        status = '执行失败'
    else:
        status = '部分完成'
    summary = f'{len(successful)}/{count} 个目标正常退出 · {failed} 次失败 · {active} 次未结算'
    if cancelled:
        summary += f' · {cancelled} 次已终止'
    stage('experiment', '实验执行', status, summary + (' · 缺产物' if missing_artifacts else ''), lines, artifacts)

    grouped = {ident: [] for ident in claims}
    for check in data['checks']:
        if check.get('claim_id') in grouped:
            grouped[check['claim_id']].append(check)
    results = {ident: compare(claim, grouped[ident], latest_runs.get(ident), files) for ident, claim in claims.items()}
    deviations = {ident for ident, result in results.items() if result == '与参考值有差异'}
    for ident in deviations:
        results[ident] = '未通过'
    for ident in originals:
        if results[ident] == '未开始' and ident in pilots:
            results[ident] = '试运行已完成'
    for ident,plan in plans.items():
        if ident not in originals:
            continue
        if latest_runs.get(ident, {}).get('plan_id') != plan['plan_id'] and (ident in latest_runs or grouped[ident]):
            results[ident] = '需重新验证'
        child_result = results.get(plan.get('execution_claim'))
        if plan.get('scope') == 'reduced' and ident in current and child_result:
            results[ident] = child_result
            if plan.get('execution_claim') in deviations:
                deviations.add(ident)
    for goal,row in coverage.items():
        if row['run'] and not row['checked'] and results[goal] in ('自检通过','文件自检通过'):
            results[goal] = '计划证据待复核'
        if row['run'] and not current.get(goal,{}).get('goal_validity',{}).get(goal,True):
            results[goal] = '证据不可用或为空'
    passed = sum(results[goal] in ('自检通过', '文件自检通过') for goal in originals)
    lines = []
    for ident, result in results.items():
        lines.append(f'{ident} · {result}')
        for check in reversed(grouped[ident]):
            stamp = f" · {check['created_at']}" if check.get('created_at') else ''
            lines.append(f'{ident} · {check_line(check)}{stamp}')
    unlinked = len(data['checks']) - sum(map(len, grouped.values()))
    if unlinked:
        lines.append(f'{unlinked} 条核查未关联已登记目标，不计入通过数。')
    outcomes = {results[ident] for ident in originals}
    variants = ('替代方案验证通过','调整方案验证通过','减量验证通过')
    if '未通过' in outcomes:
        status = '未通过'
    elif count and passed==count:
        status = '验证通过'
    elif count and outcomes.issubset({'自检通过','文件自检通过',*variants}):
        status = next(label for label in variants if label in outcomes)
    elif '参数待核对' in outcomes:
        status = '参数待核对'
    elif outcomes.intersection(('参考值待核对','缺少数值核查','证据不可用或为空','证据待确认','指标已核查，样本量未确认')):
        status = '证据不足'
    else:
        status = '部分完成' if passed else '待验证' if successful or data['checks'] else '未开始'
    stage('verify', '结果验证', status, f"{passed}/{count} 个目标自检通过 · {len(data['checks'])} 条记录",
          lines, [source(check['details']) for check in data['checks']])
    if status == '未通过' and all(ident in deviations for ident in originals if results[ident] == '未通过'):
        stages[-1]['displayStatus'] = '与参考值有差异'

    delivered = sum(bool(files.get(name)) for name in outputs)
    lines = [f"{'已交付' if files.get(name) else '空文件' if name in files else '缺失'}：{name}" for name in outputs]
    if any(run.get('scope') == 'reduced' for run in runs):
        lines.append('包含减量或变更方案的实验，子目标的结果不能替代原始目标验证。报告应列出抽样、对照、协议差异与局限。')
    report_types = {'验证通过':'已生成','减量验证通过':'减量复现报告','替代方案验证通过':'替代实验报告','调整方案验证通过':'调整实验报告'}
    status = '未生成'
    if final:
        status = '阶段性报告'
        stamp = data.get('reportTimes',{}).get(final)
        if stamp and changed_since(stamp, [*runs,*data['checks'],*plans.values()]):
            status = '待更新'
        elif (delivered==len(outputs) and not data['blocked'] and len(successful)==count and not missing_artifacts
              and not active and stages[0]['status']=='已完成'):
            status = report_types.get(stages[3]['status'],'阶段性报告')
    stage('package', '复现报告', status, f'{delivered}/{len(outputs)} 份约定文件非空', lines, outputs)

    if data['blocked']:
        scoped = block.get('scope') == 'experiment'
        affected = '、'.join(block.get('claims', [])) if scoped else '任务'
        item = stages[2] if scoped else next((stage for stage in stages[:4] if stage['status'] not in
            ('已完成','减量实验已完成','替代实验已完成','调整实验已完成','验证通过',*variants)),stages[4])
        completed_variant = scoped and block.get('claims') and item['status'] in ('替代实验已完成','调整实验已完成','减量实验已完成') and all(
            ident in current and current[ident].get('scope') == 'reduced' for ident in block.get('claims', []))
        if completed_variant:
            item['displayStatus'] = item['status']
        if item['status'] not in ('等待材料','等待确认','待调整方案','准备失败','需检查环境','阶段性报告','待更新'):
            item['status'] = '部分完成' if scoped and any(ident not in block.get('claims',[]) and run_status(run)=='正常退出'
                                                       for ident,run in current.items()) else '已阻塞'
        item['lines'].insert(0, f"{affected} 阻塞：{data['blocked']}")
    completed = {ident for ident, run in current.items() if (coverage[ident]['complete']
                 if ident in coverage and run.get('scope')=='full' else run_status(run) == '正常退出' and run.get('plan_id')
                 and run['run_id'] not in incomplete and run.get('completion', {}).get('status') == 'complete')}
    original = {ident for ident in completed if current[ident].get('scope') == 'full'
                and results[ident] in ('自检通过', '文件自检通过')}
    completion = dict(total=count, pipeline=len(successful), plan=len(completed), original=len(original))
    return {'stages': stages, 'results': results, 'deviations': sorted(deviations), 'passed': passed, 'finalReport': final,
            'completion': completion}


def markdown(task_id, stage):
    header = [f"# {stage['title']}", f"任务 `{task_id}` · {stage['status']} · {stage['summary']}", DISCLAIMER]
    entries = '\n'.join('- ' + ' '.join(line.splitlines()) for line in stage['lines'])
    return '\n\n'.join([*header, entries]) + '\n'
