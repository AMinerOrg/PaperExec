import { useEffect, useRef, useState } from 'react'
import { ChevronRight } from 'lucide-react'
import { Evidence, Run, useRead } from './shared'
import { Completion, Parameters, variant } from './Planning'
import { Elapsed, RunAction } from './RunControls'
import { t } from './i18n'

const activities:Record<string,string> = {training:'模型训练',inference:'模型推理',evaluation:'评测',recompute:'指标复算',structure:'结构验证',
  setup:'依赖安装',probe:'环境检查',explore:'方法探索',pilot:'试运行',repair:'修复验证',unclassified:'其他执行记录'}

function targets(run:Run) {
  if (run.scope==='full' && run.claim_ids?.length) return run.claim_ids
  return run.parent_claim ? [run.parent_claim] : run.claim_ids || []
}

export function organize(runs:Run[]) {
  const index = new Map(runs.map(run => [run.run_id,run]))
  const groups = new Map<string,Run[]>()
  const pilots = new Map<string,Run[]>()
  const preparation = new Map<string,Run[]>()
  for (const run of runs) {
    let origin = run
    const seen = new Set<string>()
    while (!origin.plan_id && origin.scope==='repair' && origin.parent_run && index.has(origin.parent_run) && !seen.has(origin.parent_run)) {
      seen.add(origin.parent_run)
      origin = index.get(origin.parent_run)!
    }
    const role = origin.activity || origin.scope || 'experiment'
    const goal = targets(origin).join(',')
    const auxiliary = !goal || ['setup','probe','explore','unclassified'].includes(role)
    const list = auxiliary ? preparation : origin.scope==='pilot' ? pilots : groups
    const key = role==='explore' ? `${origin.mve_metrics ? 'mve' : 'explore'}:${goal}` : auxiliary ? role : origin.plan_id || JSON.stringify([goal,origin.scope,origin.pilot_samples,origin.executor])
    if (!list.has(key)) list.set(key,[])
    list.get(key)!.push(run)
  }
  return {groups,pilots,preparation}
}

function label(run:Run,data:Evidence) {
  if (run.mve_metrics) return `${t('最小可验证实验')} · ${run.mve_metrics.join(' / ')}`
  const names = targets(run).flatMap(id => Object.keys(data.claims.find(claim => claim.id===id)?.metrics || {}))
  const metric = names.join(' / ') || run.settings?.metrics.map(name => name.split('=')[0]).join(' / ')
  const kind = activities[run.evidence_kind || ''] || activities[run.scope || ''] || activities[run.activity || '']
  const scale = run.pilot_samples ?? run.planned_samples
  const method = variant(run.settings) || (run.scope==='reduced' ? t('减量评估') : '')
  const fallback = data.claims.find(claim => targets(run).includes(claim.id))?.description || run.purpose || t('其他执行记录')
  const basis = run.pilot_samples!=null ? t('申报数量') : run.completion?.valid!==run.planned_samples ? t('计划') : ''
  const quantity = run.work_unit!=='fixed' && scale!=null && [basis,scale,run.work_unit && run.work_unit!=='samples' ? run.work_unit : t('条')].filter(value => value!=='').join(' ')
  return [kind ? t(kind) : '',metric || (!kind && fallback),method,quantity].filter(Boolean).join(' · ')
}

function status(run:Run) {
  if (run.executor==='ssh' && run.remote?.state==='reconnecting') return 'SSH 重连中'
  if (run.executor==='ssh' && run.remote?.state==='unknown') return '远程退出未确认'
  if (run.cancelled) return '已终止'
  if (run.timed_out) return '执行超时'
  if (run.returncode==null) return run.status==='pending' ? '已退出，待归档' : run.status==='running' ? '运行中' : '状态未知'
  if (run.returncode!==0) return run.error_type==='dependency_error' ? '依赖缺失' : /TimeoutExpired/.test(run.error_signature || '') ? '子进程超时' : '执行失败'
  if (run.settings_invalid || run.settings_mismatch?.length) return '参数待核对'
  if (run.result_error) return run.result_error.reason==='partial_results' ? '部分完成' : '无有效结果'
  if (run.mve_metrics) return run.completion?.status==='complete' ? '最小流程跑通' : '最小流程未通过'
  if (run.completion && run.completion.status!=='complete') return '完成量待核对'
  return '执行完成'
}

function Badge({run}:{run:Run}) {
  const result = status(run)
  const color = result==='执行完成' || result==='最小流程跑通' ? 'good' : run.cancelled || run.returncode==null ? 'badge' : run.returncode===0 ? 'badge attention' : 'bad'
  return <span className={color}>{t(result)}</span>
}

function elapsed(seconds:number) {
  const rounded = Math.round(seconds)
  return rounded<60 ? `${rounded} ${t('秒')}` : `${Math.floor(rounded/60)} ${t('分钟')} ${rounded%60} ${t('秒')}`
}

export function Progress({data}:{data:Evidence}) {
  const completion = data.workflow?.completion
  const active = data.runs.filter(run => run.returncode==null && !run.cancelled && !run.timed_out).sort((left,right) => Number(right.status==='running')-Number(left.status==='running'))
  const pending = data.plans?.find(plan => plan.status==='needs_approval')
  const stage = data.workflow?.stages.find(item => item.key==='experiment')
  const latest = data.runs.find(run => run.activity==='experiment' || run.scope==='pilot')
  const scoped = !!data.blockedClaims?.length
  const state = active.length ? status(active[0]) : pending ? '等待确认' : stage?.displayStatus || stage?.status || (latest && status(latest))
  if (!state && !data.blocked) return null
  return <section className="trial-progress">
    <strong>{t('当前进展')} · {t(state || '已阻塞')}</strong>
    {!!data.compute?.used && <small className="hint"> · {t('累计实验计算')} {elapsed(data.compute.used)}</small>}
    {!!completion?.total && <p>{t('流程跑通')} {completion.pipeline}/{completion.total} · {t('方案完成')} {completion.plan}/{completion.total} · {t('原目标自检通过')} {completion.original}/{completion.total}</p>}
    {active.map(run => <div key={run.run_id}>
      <p>{label(run,data)} {run.status==='running' && <Elapsed runs={[run]}/>}</p>
      {run.allocation && (run.allocation.phase ? <p className={run.allocation.at_risk ? 'notice' : 'hint'}>
        {run.allocation.phase} {run.allocation.completed}/{run.allocation.total} · {t('预计还需')} {elapsed(run.allocation.eta_seconds!)} · {t('本阶段可用')} {elapsed(run.allocation.available_seconds!)} · {t('后续预留')} {elapsed(run.allocation.reserve_seconds!)}
      </p> : <p>{t('已处理')} {run.allocation.completed} · {t('预计完成量')} {run.allocation.projected}</p>)}
    </div>)}
    {!active.length && pending && <p>{t('请在总览核对实验设置')}</p>}
    {data.blocked && <details className="previous"><summary>{t(scoped ? '原目标受限' : '任务受阻')}</summary><p>{data.blocked}</p></details>}
  </section>
}

function Log({base, run}: {base: string; run: Run}) {
  const [channel,setChannel] = useState('stdout')
  const ref = useRef<HTMLPreElement>(null)
  const follow = useRef(true)
  const running = run.returncode == null
  const {data, error: readError} = useRead<{text: string; truncated: boolean}>(`${base}/logs/${run.run_id}/${channel}`,running ? 1500 : 0)
  useEffect(() => { if (ref.current && follow.current) ref.current.scrollTop = ref.current.scrollHeight }, [data])
  return <div className="log">
    <div className="row">{['stdout','stderr'].map(name => <button key={name} className={channel === name ? 'active' : ''} onClick={() => {follow.current = true; setChannel(name)}}>{name}</button>)}</div>
    {data?.truncated && <small>{t('显示最近 64 KiB')}</small>}
    <pre ref={ref} onScroll={event => {const node = event.currentTarget; follow.current = node.scrollHeight-node.scrollTop-node.clientHeight < 30}}>{readError || data?.text || '暂无输出'}</pre>
  </div>
}

interface Props {
  data:Evidence; base:string; refresh:()=>void; open:(name:string)=>void; claim:(id:string)=>void
}

function Attempt({run,data,base,refresh,open,primary}:Props & {run:Run;primary:boolean}) {
  const [expand,setExpand] = useState(false)
  const [copyStatus,setCopyStatus] = useState('')
  const workdir = run.remote?.workdir
  const count = run.completion?.valid
  const before = data.runs.slice(0,data.runs.indexOf(run))
  const checks = new Map<string,Evidence['checks'][number]>()
  for (const check of data.checks) {
    if (check.run_id===run.run_id && check.kind==='number') checks.set(`${check.claim_id}:${check.metric || check.details.expected}`,check)
  }
  return <article id={run.run_id} tabIndex={-1} className="trial-attempt">
    <div className="trial-meta">
      {run.status==='running' && run.returncode==null ? <Elapsed runs={[run]}/> : run.duration_seconds!=null && elapsed(run.duration_seconds)}
      {count!=null && <span>{run.work_unit && run.work_unit!=='samples' ? run.work_unit : t('有效样本')} {count}</span>}
      {run.executor && <span>{run.executor==='ssh' ? 'SSH' : run.executor==='opensandbox' ? 'OpenSandbox' : t('本机')}</span>}
      {typeof run.remote?.elapsed==='number' && <span>{t('远程执行')} {Number(run.remote.elapsed.toFixed(2))}s</span>}
    </div>
    {run.remote?.state==='unknown' && <p className="notice">{t(run.executor==='ssh' ? '远程退出未确认' : '释放未确认，请检查实例')}</p>}
    {Object.entries(data.coverage || {}).map(([goal,row]) => row.candidate?.run===run.run_id && <p key={goal} className="trial-target">
      {goal} · {data.claims.find(item=>item.id===goal)?.description} · {t(row.associated ? '事后关联（非正式证据）' : '候选产物（哈希匹配）')} · {row.candidate.path}
    </p>)}
    {run.exploration && <p>{run.exploration.question} · {t('停止条件')}：{run.exploration.stop_when}</p>}
    {run.reused_python && <p>{t('未安装新依赖')} · <code>{run.reused_python}</code></p>}
    {run.executor==='ssh' && run.remote?.state==='reconnecting' && <p className="notice">{t('密码登录请在执行环境中重新认证，不要重复启动实验。')}</p>}
    {run.stage_result && <p className="notice">{t('阶段结果尚待验证')} · {run.stage_result.observed ?? '—'} / {run.stage_result.planned ?? '—'}</p>}
    {run.phases_invalid && <p className="notice">{t('阶段计时异常')}</p>}
    {run.phases && <p>{t('已记录阶段')} · {Object.entries(run.phases).map(([name,stage]) => `${name} ${Number(stage.seconds.toFixed(2))}s`).join(' · ')}</p>}
    {run.settings_mismatch?.length ? <p className="notice">{t('参数待核对')} · {run.settings_mismatch.join(' / ')}</p> : null}
    {[...checks].map(([name,check]) => {
      const {actual,expected,evidence_precheck} = check.details
      if (actual==null || expected==null || evidence_precheck!=='verified') return null
      const difference = actual-expected
      const criterion = check.tolerance_source==='posthoc' ? '事后容差，仅供比较' : check.tolerance_source==='preregistered' ? '预登记容差' : '精确匹配'
      return <p className="trial-result" key={name}>{targets(run).length>1 && `${check.claim_id} · `}{check.metric || t('实测值')} <b>{Number(actual.toPrecision(5))}</b> · {t('参考值')} {expected} · {t('差异')} {difference>0 ? '+' : ''}{Number(difference.toPrecision(6))}
        {check.tolerance_source && <span> · {t(criterion)} {check.details.effective_tolerance} · {t(check.passed ? '范围内' : '超出范围')}</span>}</p>
    })}
    <details className="previous">
      <summary>{t('运行详情')}</summary>
      <small>{[run.run_id,run.plan_id,run.started_at && new Date(run.started_at).toLocaleString()].filter(Boolean).join(' · ')}</small>
      {run.purpose && <p>{run.purpose}</p>}
      {run.request_id && <small>{t('提交标识')} · {run.request_id}</small>}
      <Completion run={run}/>
      {run.resumed_from && <p>{t('恢复自')} {run.resumed_from}</p>}
      {workdir && <div className="run-actions run-directory"><small>{t('执行目录')} · {workdir}</small>
        <button className="link" onClick={async () => {
          try {await navigator.clipboard.writeText(workdir);setCopyStatus('路径已复制')} catch {setCopyStatus('请手动复制路径')}
        }}>{t(copyStatus || '复制路径')}</button></div>}
      {primary && run.settings && <Parameters settings={run.settings} run={run}/>}
      {run.returncode!=null && run.returncode!==0 && <p className="error">{t('退出码')} {run.returncode} · {run.error_signature || run.error_type}</p>}
      <details className="previous"><summary>{t('执行命令')}</summary><pre>{run.command_display || run.command?.join(' ') || t('等待运行记录')}</pre></details>
      {run.artifacts?.map((item,index) => {
        const path = typeof item === 'string' ? item : item.path
        const reused = before.some(newer => newer.artifacts?.some(file => (typeof file==='string' ? file : file.path)===path))
        return <button className="link" disabled={reused || data.files[path]==null || typeof item!=='string' && item.exists===false} key={index} onClick={() => open(path)}>{path}{reused && ` · ${t('后续运行已使用此路径')}`}</button>
      })}
    </details>
    {Object.keys(run.remote?.partial || {}).map(path => <button key={path} className="link" onClick={() => open(path)}>{t('未验证的中间产物 ·')} {path}</button>)}
    <div className="run-actions"><button className="link" onClick={() => setExpand(!expand)}>{expand ? t('收起日志') : t('查看日志')}<ChevronRight/></button>
      <RunAction base={base} run={run} refresh={refresh}/></div>
    {expand && <Log base={base} run={run}/>}
  </article>
}

export function TrialGroups({list,section,...props}:Props & {list:Map<string,Run[]>;section:'formal'|'pilot'|'support'}) {
  const {data,claim} = props
  return <>{[...list].map(([key,rows],index) => {
    const primary = rows.find(run => run.scope!=='repair') || rows[0]
    const active = rows.some(run => run.returncode==null)
    const previous = rows.filter(run => run!==primary)
    const goal = data.claims.find(item => item.id===primary.parent_claim)
    const title = primary.reused_python ? t('复用已有 Python') : primary.mve_metrics ? label(primary,data) :
      key.startsWith('explore:') ? `${t('方法探索')} · ${goal?.title || goal?.description || primary.parent_claim}` : section==='support' ? t(activities[key] || '其他执行记录') : label(primary,data)
    return <details className="trial" key={key} open={active || section==='formal' && index===0}>
      <summary><span>{title}{rows.length>1 && <small> · {rows.length} {t('次运行')}</small>}</span><Badge run={rows.find(run => run.returncode==null) || primary}/></summary>
      {section!=='support' && (primary.claim_ids?.length ? primary.claim_ids : targets(primary)).map(id => {
        const target = data.claims.find(item => item.id===id)
        const original = data.claims.find(item => item.id===target?.parent_claim)
        const text = original?.description || target?.description
        return text && text!==title ? <p className="trial-target" key={id}>{text}</p> : null
      })}
      {primary.settings?.planned.dataset && <small>{t('数据集')} · {primary.settings.planned.dataset}</small>}
      {primary.claim_ids?.map(id => data.workflow && <button className="link" key={id} onClick={() => claim(id)}>{t('查看核查结果')}{primary.claim_ids!.length>1 && ` · ${data.claims.find(item => item.id===id)?.description || id}`}</button>)}
      <Attempt {...props} run={primary} primary/>
      {previous.map((run,position) => <details key={run.run_id} className="previous" open={run.returncode==null}>
        <summary>{run.scope==='repair' ? t('修复验证') : `${t('第')} ${previous.length-position} ${t('次尝试')}`} · <span>{t(status(run))}</span></summary>
        <Attempt {...props} run={run} primary={false}/>
      </details>)}
    </details>
  })}</>
}
