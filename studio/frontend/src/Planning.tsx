import { useState } from 'react'
import { languageRequest, t } from './i18n'
import { ChevronDown, SlidersHorizontal } from 'lucide-react'
import { api, Evidence, ExperimentPlan, ExperimentSettings, Modal, Run, Scale, Workspace, workspacePath } from './shared'

const presets = [0,15,30,60]

function scaleLabel(scale:Scale) {
  if (scale.mode==='auto') return t('智能规划')
  if (scale.mode==='original') return t('全量实验')
  if (scale.mode==='percent') return `目标 ${scale.value}%`
  return `${scale.mode==='cap' ? '最多 ' : '精确 '}${scale.value} 条`
}

export function Planning({workspace,busy,refresh}:{workspace:Workspace; busy:boolean; refresh:()=>void}) {
  const saved:Scale = workspace.scale ?? {mode:workspace.strategy==='full' ? 'original' : 'auto',value:null,minimum:1}
  const limit = workspace.max_download_mb ?? 500
  const strategy = workspace.strategy ?? 'auto'
  const legacy = [saved.value != null && scaleLabel(saved), saved.minimum!==1 && `最低 ${saved.minimum} 条`,
    limit!==500 && `下载上限 ${limit} MiB`, strategy==='reduced' && '允许自动减量',
    strategy==='full' && saved.mode!=='original' && '不足时停止'].filter(Boolean).join(' · ')
  const [open,setOpen] = useState(false)
  const [reset,setReset] = useState(false)
  const preserve = !!legacy && !reset
  const [full,setFull] = useState(false)
  const [minutes,setMinutes] = useState(0)
  const [custom,setCustom] = useState(false)
  const [error,setError] = useState('')
  const [saving,setSaving] = useState(false)
  const invalid = !Number.isInteger(minutes) || minutes<(custom ? 1 : 0) || minutes>10080
  async function save() {
    setSaving(true); setError('')
    try {
      await api(workspacePath(workspace.id)+'/planning',{
        scale:preserve ? saved : {mode:full ? 'original' : 'auto',value:null,minimum:1},
        strategy:preserve ? strategy : full ? 'full' : 'auto',budget_seconds:minutes*60,max_download_mb:preserve ? limit : 500},'PUT')
      refresh(); setOpen(false)
    } catch (error) {setError((error as Error).message)} finally {setSaving(false)}
  }
  return <>
    <button className="setting" title={t('复现策略')} disabled={busy} onClick={() => {
      const duration = (workspace.budget_seconds || 0)/60
      setFull(saved.mode==='original'); setReset(false); setCustom(!presets.includes(duration))
      setMinutes(duration); setError(''); setOpen(true)
    }}><SlidersHorizontal/><span>{scaleLabel(saved)}{legacy && ' · 旧版约束'}{!!workspace.budget_seconds && ` · ${workspace.budget_seconds/60} ${t('分钟')}`}</span><ChevronDown/></button>
    {open && <Modal title={t('复现设置')} close={() => setOpen(false)}>
      {preserve && <div className="notice">旧版约束：{legacy}。保留时仅修改时间预算。
        <button className="link" onClick={() => setReset(true)}>清除旧版约束</button></div>}
      <label className="field">{t('复现模式')}<select disabled={preserve} value={full ? 'original' : 'auto'} onChange={event => setFull(event.target.value==='original')}>
        <option value="auto">{t('智能规划')}</option><option value="original">{t('全量实验')}</option>
      </select></label>
      {!preserve && <p className="hint">{full ? t('按原始规模执行，无法完成时暂停。') : t('根据论文、资源和时间制定计划，需要减量时先确认。')}</p>}
      <p className="field">{t('实验执行预算（可选）')}</p>
      <div className="choices">{presets.map(value => <button key={value} className={!custom && value===minutes ? 'chosen' : ''} onClick={() => {setCustom(false);setMinutes(value)}}>{value ? `${value} ${t('分钟')}` : t('不限')}</button>)}
        <button className={custom ? 'chosen' : ''} onClick={() => setCustom(true)}>{t('自定义')}</button></div>
      {custom && <label className="field">{t('预算（分钟）')}<input type="number" min={1} max={10080} value={minutes || ''} onChange={event => setMinutes(Number(event.target.value))}/></label>}
      {invalid ? <p className="notice">{t('请输入 1–10080 之间的整数。')}</p> : !!minutes && <p className="hint">{t('累计试运行、正式实验和重试。修改总额不清零已用时间，不影响已启动的实验。')}</p>}
      {error && <p className="error">{error}</p>}
      <footer><button onClick={() => setOpen(false)}>{t('取消')}</button><button className="primary" disabled={saving || invalid} onClick={save}>{t('应用设置')}</button></footer>
    </Modal>}
  </>
}

function duration(seconds?:number|null) {
  if (seconds==null) return t('待测')
  if (seconds<60) return `${seconds} ${t('秒')}`
  const minutes = Math.ceil(seconds/60)
  return minutes<60 ? `${minutes} ${t('分钟')}` : `${Math.floor(minutes/60)} ${t('小时')}${minutes%60 ? ` ${minutes%60} ${t('分钟')}` : ''}`
}

function continuePlan(base:string,workspace:string,plan:string,digest:string,fixed=false) {
  return api(`${base}/plans/continue`,{workspace_id:workspace,plan_id:plan,digest,fixed,...languageRequest()})
}

export function Portfolio({summary,plans=[],base,readonly,refresh,workspace}:{summary:NonNullable<Evidence['portfolio']>; plans?:ExperimentPlan[]; base:string; readonly:boolean; refresh:()=>void;workspace?:string}) {
  const [busy,setBusy] = useState(false)
  const [message,setMessage] = useState('')
  async function approve() {
    setBusy(true)
    try {
      if (workspace) await continuePlan(base,workspace,'all',summary.digest)
      else await api(`${base}/task-plan/approve?digest=${summary.digest}`,{})
      setMessage(workspace ? t('已提交，请在会话中查看进度。') : '已确认。发送“继续执行计划”后再启动实验。'); refresh()
    } catch (error) {setMessage((error as Error).message); setBusy(false)}
  }
  return <section className="summary">
    {!!summary.pending.length && <b>{summary.pending.length} {t('项待确认')}</b>}
    <p>{t('剩余串行估算')} {duration(summary.seconds)} · 含预留 {duration(summary.reserve_seconds)} · 下载约 {summary.download_mb} MiB</p>
    {plans.filter(plan => summary.pending.includes(plan.plan_id)).map(plan => <p key={plan.plan_id}>
      <b>{(plan.claim_ids || [plan.claim]).join(' / ')}</b> · {plan.samples!==plan.planned_samples && `${plan.samples} → `}{plan.adaptive_max ? `授权 ${plan.minimum}–${plan.adaptive_max}` : plan.planned_samples} {t('条 ·')} {duration(plan.estimated_compute_seconds)}
      {!!plan.protocol_changes?.length && ` · ${plan.protocol_changes.join('、')}`}</p>)}
    {summary.issues.map(issue => <p className="notice" key={issue}>{issue}</p>)}
    {!!summary.fallbacks?.length && <p className="notice">确认全部将允许以下全量实验仅本次减量：{summary.fallbacks.join('；')}</p>}
    {!!summary.waiting?.length && <p className="hint">{t('等待补充估时，暂不能批量确认')}</p>}
    {!readonly && summary.pending.length>0 && <button className="link" disabled={busy || summary.issues.length>0 || !!summary.waiting?.length} onClick={approve}>{workspace ? t('确认全部并继续') : summary.fallbacks?.length ? '确认全部（含本次减量）' : t('一次确认全部待审计划')}</button>}
    {message && <p role="status">{message}</p>}
  </section>
}

export function Completion({run}:{run:Run}) {
  const result = run.completion
  if (!result) return null
  if (run.work_unit==='fixed') return <p className={result.status==='complete' ? 'hint' : 'notice'}>{t(result.status==='complete' ? '已核对本次产物' : '产物待核对')}</p>
  const labels:Record<string,string> = {unknown:'完成量未知',partial:'未达计划量',complete:'达到计划量',conflict:'计数冲突',invalid:'计数无效',interrupted:'未正常结束',overrun:'超出计划量'}
  const source:Record<string,string> = {predictions:'逐样本核对',summary:'结果文件声明',log:'日志声明'}
  return <p className={result.status==='complete' ? 'hint' : 'notice'}>{t(run.adaptive_max && result.status==='complete' ? '达到约定范围' : labels[result.status])}
    {result.processed!=null && ` · ${t('处理')} ${result.processed}`}
    {result.valid!=null && ` · ${t('有效')} ${result.valid}`}
    {result.failed!=null && ` · ${t('失败')} ${result.failed}`}
    {result.skipped!=null && ` · ${t('跳过')} ${result.skipped}`}
    {result.valid!=null && !!run.original_samples && ` · ${t('有效覆盖')} ${Number((100*result.valid/run.original_samples).toFixed(2))}%`}
    {result.source && source[result.source] && ` · ${t(source[result.source])}`}
  </p>
}

export function variant(settings?:ExperimentSettings) {
  return settings?.alignment==='substitute' ? t('替代方案') : settings?.alignment==='adjusted' ? t('参数调整') : ''
}

export function Parameters({settings,run}:{settings?:ExperimentSettings;run?:Run}) {
  if (!settings) return null
  const {planned,original,metrics,reason} = settings
  const reported = run?.reported_settings || {}
  const labels:Record<string,string> = {model:'模型',model_version:'模型版本',dataset:'数据集',dataset_version:'数据版本',method:'方法',
    split:'数据划分',samples:'样本量',methods:'方法数量',repeats:'重复次数',epochs:'训练轮次',batch_size:'Batch Size',seed:'随机种子'}
  const keys = [...new Set([...Object.keys(planned),...Object.keys(reported)])].filter(name =>
    !['samples','methods','repeats','split'].includes(name) || name in reported || (name!=='samples' && name in original && original[name]!==planned[name]))
  const showOriginal = keys.some(name => name in original && original[name]!==planned[name])
  return <>
    {metrics.length>0 && <p>{t('评价指标')} · {metrics.join(' / ')}</p>}
    {reason && <p>{t('调整原因')} · {reason}</p>}
    {keys.length>0 && <table className="parameter-table">
      <thead><tr><th>{t('参数')}</th>{showOriginal && <th>{t('论文原始')}</th>}<th>{t('计划')}</th>{run && <th>{t('产物报告值')}</th>}</tr></thead>
      <tbody>{keys.map(name => <tr key={name} className={run?.settings_mismatch?.includes(name) ? 'different' : undefined}>
        <th scope="row">{Object.hasOwn(labels,name) ? t(labels[name]) : name}</th>
        {showOriginal && <td>{original[name] ?? '—'}</td>}<td>{planned[name] ?? '—'}</td>{run && <td>{reported[name] ?? '—'}</td>}
      </tr>)}</tbody>
    </table>}
    {run && keys.some(name => !Object.hasOwn(reported,name)) && <p className="hint">{t('— 表示未记录，不以计划值推断实际值。')}</p>}
    {(run?.settings_invalid || !!run?.settings_mismatch?.length) && <p className="notice">{t('产物参数与计划不符或记录冲突，请核对后重新规划。')}</p>}
  </>
}

export function PlanInputs({plan}:{plan:ExperimentPlan}) {
  const routes:Record<string,string> = {evaluation:'评测',inference:'模型推理',training:'模型训练',recompute:'指标复算',structure:'结构验证'}
  return <>
    <p className="hint">{t(routes[plan.evidence_kind] || plan.evidence_kind)}
      {plan.split && ` · ${plan.split}`}{plan.sample_file && ` · ${plan.sample_file}`}
      {plan.sample_basis && ` · ${t(plan.sample_basis==='fixed' ? '固定工作量' : plan.sample_basis==='verified_rows' ? '已核对行数' : '申报数量')}`}
      {!!plan.repeats && plan.repeats>1 && ` · ${t('重复次数')} ${plan.repeats}`}</p>
    {plan.compatibility_warnings?.map(warning => <p className="notice" key={warning}>{t(warning)}</p>)}
    {plan.phase_seconds && <p className="hint">{t(plan.history ? '历史阶段估时' : '试运行阶段估时')} · {Object.entries(plan.phase_seconds).map(([name,seconds]) => `${name} ${duration(Math.ceil(seconds))}`).join(' · ')}</p>}
    {plan.status==='needs_pilot' && plan.pilot_budget && <p className="hint">{t('试运行单次上限')} · {duration(plan.pilot_budget.cap)}</p>}
  </>
}

export function PlanCard({plan,run,base,readonly,refresh,title,workspace}:{plan:ExperimentPlan; run?:Run; base:string; readonly:boolean; refresh:()=>void; title?:string; workspace?:string}) {
  const [message,setMessage] = useState('')
  const [confirmed,setConfirmed] = useState(false)
  const [busy,setBusy] = useState(false)
  const expired = !!plan.deadline && plan.deadline*1000 <= Date.now()
  const labels = {ready:t('可执行'), needs_approval:t('待确认'), blocked:t('不可执行'), needs_pilot:t('需试运行'),needs_download:t('等待材料'),waiting_reservation:t('等待预算结算')}
  const legacy = !plan.sample_basis && !plan.settings && !run && !plan.approved && plan.status!=='needs_approval'
  const change = variant(plan.settings)
  const scale = plan.settings?.sample_scope || plan.scope
  const status = run ? (run.returncode==null ? t('已提交') : run.cancelled ? t('已终止') : run.timed_out || run.returncode!==0 ? t('执行失败') : t('已执行')) : plan.declined ? t('已停止') : expired ? t('预算到期') : legacy ? t('待重新评估') : plan.approved ? t('已确认') : labels[plan.status]
  const disabled = busy || expired || confirmed || !plan.preview_sha256
  async function decide(decline=false,fixed=false) {
    setBusy(true)
    try {
      if (workspace && !decline && plan.preview_sha256) {
        await continuePlan(base,workspace,plan.plan_id,plan.preview_sha256,fixed)
        setConfirmed(true); setMessage(t('已提交，请在会话中查看进度。')); refresh()
        return
      }
      const params = new URLSearchParams()
      if (plan.preview_sha256) params.set('digest',plan.preview_sha256)
      if (decline) params.set('decline','true')
      if (fixed) params.set('fixed','true')
      await api(`${base}/plans/${plan.plan_id}/approve${params.size ? '?'+params : ''}`,{})
      setConfirmed(true); setMessage(decline ? (plan.full_fallback ? '已保留全量要求，本次不启动实验。' : '已停止本次方案，未启动实验。') : '已确认。发送“继续执行计划”启动实验。'); refresh()
    } catch (error) {setMessage((error as Error).message)} finally {setBusy(false)}
  }
  return <section className="summary" id={plan.plan_id} tabIndex={-1}>
    <h3>{t('实验设置')}<span className="badge">{run?.settings_invalid || run?.settings_mismatch?.length ? t('参数待核对') : status}</span></h3>
    {title && <p>{title}</p>}
    <dl className="settings-grid">
      <dt>{t('执行环境')}</dt><dd>{plan.executor==='ssh' ? 'SSH' : plan.executor==='local' ? t('本机') : 'OpenSandbox'}</dd>
      <dt>{t('实验规模')}</dt><dd>{legacy ? t('待确认') : change || plan.evidence_kind==='structure' ? t(scale==='full' ? '全量样本' : '减量样本') : t(scale==='full' ? '全量实验' : '减量实验')}</dd>
      {(change || plan.settings?.alignment==='original') && <><dt>{t('实验方案')}</dt><dd>{change || t('原始方案')}</dd></>}
      {plan.population!=null && <><dt>{t('协议筛选')}</dt><dd>{plan.population} → {plan.samples} · {plan.protocol_filter}</dd></>}
      {!!plan.primary_samples && <><dt>{t('主要实验 / 辅助验证')}</dt><dd>{plan.primary_samples} / {plan.auxiliary_samples}</dd></>}
      {plan.work_unit!=='fixed' && <><dt>{plan.work_unit && plan.work_unit!=='samples' ? plan.work_unit : t(legacy ? '原计划样本量' : '计划样本')}</dt><dd>{legacy ? `${plan.samples} · ${t('未核实')}` : `${plan.planned_samples} / ${plan.samples}`}</dd></>}
      {plan.requested_samples!=null && plan.requested_samples!==plan.samples && plan.requested_samples!==plan.planned_samples && <><dt>{t('约定样本量')}</dt><dd>{plan.requested_samples}</dd></>}
      <dt>{t('预计耗时')}</dt><dd>{duration(plan.estimated_compute_seconds)}</dd>
    </dl>
    <PlanInputs plan={plan}/>
    <Parameters settings={plan.settings} run={run}/>
    {plan.scope==='reduced' && plan.planned_samples<plan.samples && <progress className="coverage" aria-label={t('计划覆盖原始样本')} value={plan.planned_samples} max={plan.samples}/>}
    {run && <Completion run={run}/>}
    {plan.statistical_minimum && <p>独立 [0,1] 均值 · 置信度 {Number(((plan.confidence ?? 0)*100).toFixed(2))}% · 绝对误差 ±{plan.iid_margin} · 保守下限 {plan.statistical_minimum} {t('条')}</p>}
    {plan.fixed_blocks ? <p>已固定为 {plan.planned_samples} 条，不再自动调整。</p> : plan.adaptive_max && <p>按耗时调整 · 每块最多 {plan.block_size} 条 · 授权范围 {plan.minimum}–{plan.adaptive_max} {t('条')}</p>}
    {!plan.settings && plan.planned_epochs && <p>计划训练 {plan.planned_epochs} 轮</p>}
    {!plan.settings && plan.planned_batch && <p>计划 Batch Size：{plan.planned_batch}</p>}
    {!plan.settings && plan.approved && !!plan.protocol_changes?.length && <p>已确认：{plan.protocol_changes.join('、')}</p>}
    {plan.capacity!=null && plan.capacity<(plan.requested_samples ?? plan.samples) && <p>当前资源与预算预计最多支持 {plan.capacity} 个样本。</p>}
    {(plan.method_count ?? plan.methods)>1 && <p>{t('方法数量')} · {plan.method_count ?? plan.methods}</p>}
    {!!plan.download_mb && plan.status==='needs_download' && <p>{t('预计下载')} {Math.ceil(plan.download_mb*(plan.sharded ? plan.planned_samples/plan.samples : 1))} MiB</p>}
    {plan.comparison && <p>同规模估时：本机 {duration(plan.comparison.seconds.local)} · 沙盒 {duration(plan.comparison.seconds.opensandbox)}（含传输 {duration(plan.comparison.transfer_seconds)}）。预计{plan.comparison.suggested==='local' ? t('本机') : t('沙盒')}更快，未自动切换。</p>}
    {plan.protocol && <p>{t('实验协议：')}{plan.protocol}</p>}
    {!plan.approved && plan.reasons.map(reason => <p key={reason} className={plan.status==='needs_pilot' || plan.status==='waiting_reservation' ? 'hint' : 'notice'}>{t(reason)}</p>)}
    {plan.scope==='reduced' && <p className="hint">{t(change ? '变更后的实验单独验证，不替代原目标。' : '减量结果单独验证，不替代原目标。')}</p>}
    {plan.approved && !run && !message && !readonly && <p className="hint">{t('该版本已确认，等待执行。')}</p>}
    {plan.status==='needs_approval' && !readonly && (plan.full_fallback ? <>
      <p className="hint">只对这份计划生效，沿用剩余预算。也可调整预算后重新规划。</p>
      <div className="choices">
        <button disabled={disabled} onClick={() => decide()}>{t(workspace ? '本次减量并继续' : '本次采用减量方案')}</button>
        <button disabled={disabled} onClick={() => decide(true)}>{t('保持全量并停止')}</button>
      </div>
    </> : <div className="choices">
      {plan.block_size && <button disabled={disabled} onClick={() => decide(false,true)}>固定 {plan.planned_samples} {t('条')}{workspace && t('并继续')}</button>}
      <button disabled={disabled} onClick={() => decide()}>{workspace ? t(plan.block_size ? '确认调整范围并继续' : '确认并继续') : plan.block_size ? '确认分块调整范围' : plan.protocol_changes?.length ? t('确认实验参数变更') : plan.scope==='full' ? t('确认恢复全量') : t('确认这份减量方案')}</button>
      <button disabled={disabled} onClick={() => decide(true)}>{t('停止本次方案')}</button>
    </div>)}
    {message && <p role="status">{message}</p>}
  </section>
}
