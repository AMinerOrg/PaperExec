import { useEffect, useState, type Ref } from 'react'
import { languageRequest, t } from './i18n'
import { Activity, ChevronRight, ClipboardList, FileText, Files, Folder, PanelRightClose } from 'lucide-react'
import { api, basename, capacity, Evidence, evidenceVersion, pathFor, Session, size, useRead, Workspace, workspacePath } from './shared'
import { Artifacts, DeskHandle, DocumentDesk } from './Documents'
import { tone, Workflow } from './Workflow'
import { organize, Progress, TrialGroups } from './Experiments'
import { phases } from './Process'
import { PlanCard, PlanInputs, Portfolio, variant } from './Planning'

const tabs = ['总览','目标','实验','产物']
const preparationLabels:Record<string,string> = {analyze:'文档与数据检查',tree:'获取目录',search:'查找论文',discover:'查找来源',file:'获取文件',paper:'论文',repository:'代码',probe:'检查来源'}
const blank = ['打开工作区后查看复现进度','尚未登记复现目标','暂无实验记录','暂无可用产物']
const reportName = 'reproduction-report.md'

const materialTypes:Record<string,string> = {paper:'论文',repository:'代码',dataset:'数据集',model:'模型',predictions:'作者预测',config:'配置',reference:'参考资料'}
const materialStates:Record<string,string> = {ready:'已就绪',failed:'获取失败',missing:'缺失',changed:'已变更',unreadable:'无法读取',pending:'待授权',downloading:'获取中',incomplete:'部分缺失或变更'}
const failureLabels:Record<string,string> = {timeout:'连接超时',requires_auth:'需要登录或授权',not_found:'文件不存在',rate_limited:'请求受限',
  requires_confirmation:'需要手动确认',html_instead_of_file:'返回了网页而非文件',unsupported_redirect:'不支持的跳转',policy_rejected:'来源不符合安全要求',
  connection_failed:'连接失败',checksum_mismatch:'校验值不符'}

function DownloadCard({item,base,workspace,readonly,refresh,discuss}:{item:NonNullable<Evidence['materials']>[number]; base:string; workspace?:string; readonly:boolean; refresh:()=>void; discuss?:(prompt:string)=>void}) {
  const [busy,setBusy] = useState(false)
  const [error,setError] = useState('')
  const review = item.review!
  const amount = review.bytes>=1024**3 ? `${Number((review.bytes/1024**3).toFixed(3))} GiB` : `${Math.ceil(review.bytes/1024**2)} MiB`
  async function decide(allow:boolean,local=false) {
    setBusy(true); setError('')
    try {
      if (allow && workspace) await api(`${base}/downloads/continue`,{workspace_id:workspace,digest:review.digest,...languageRequest()})
      else await api(`${base}/downloads/${review.digest}?allow=${allow}`,{})
      if (local) discuss?.('请不要下载，改用我已放在工作区内的本地材料，路径是：')
      refresh()
    } catch (reason) {setError((reason as Error).message); setBusy(false)}
  }
  return <section id={review.digest} tabIndex={-1} className="summary">
    <h3>{t('材料下载')}<span className="badge">{review.allowed==null ? t('待确认') : review.allowed ? t('已允许') : t('暂不下载')}</span></h3>
    <b>{t(materialTypes[item.kind || ''] || '材料')} · {basename(item.path)}</b>
    <p>{item.source}</p>
    <p title={`${review.bytes} 字节`}>{t('本次上限')} {amount} · {item.location==='remote' ? t('沙盒') : t('本机')}{t('可用')} {capacity(review.free)}</p>
    {review.allowed ? <p className="hint">{t('仅允许这份材料下载一次。')}</p> : review.allowed===false ? <p className="hint">可在对话中提供本地路径或指定其他来源。</p> : !readonly && <div className="choices">
      <button disabled={busy || review.free<review.bytes} onClick={() => decide(true)}>{t(workspace ? '允许下载并继续' : '允许本次下载')}</button>
      {discuss && <button disabled={busy} onClick={() => decide(false,true)}>{t('使用本地材料')}</button>}
      <button disabled={busy} onClick={() => decide(false)}>{t('暂不下载')}</button>
    </div>}
    {review.free<review.bytes && <p className="notice">{t('下载目标磁盘空间不足。')}</p>}
    {error && <p role="alert" className="error">{error}</p>}
  </section>
}

function Materials({data,open}:{data:Evidence; open:(path:string)=>void}) {
  const items = data.materials || []
  const ready = items.filter(item => item.status==='ready').length
  if (!items.length) return null
  return <details className="materials" id="materials" tabIndex={-1}>
    <summary>{t('复现材料')} {items.length > 0 && <span className={ready===items.length ? 'good' : 'bad'}>{ready}/{items.length} {t('已就绪')}</span>}</summary>
    {items.map((item,index) => <div key={index}>
      <div className="row"><strong>{t(materialTypes[item.kind || ''] || '材料')}</strong>
        <small>{item.partial && `${t('局部获取')} · `}{item.expired ? t('实例已失效') : t(materialStates[item.status || ''] || '待检查')}{item.size>0 && ` · ${size(item.size)}`}</small></div>
      {!item.members?.length && (item.preview && data.files[item.preview]!=null ? <button onClick={() => open(item.preview!)} title={item.preview}>{item.path}{item.preview!==item.path && ' · README'}</button> : item.path)}
      {!!item.members?.length && <details className="previous">
        <summary>{item.path} <span>{item.members.length} {t('个文件')}</span></summary>
        {item.preview && data.files[item.preview]!=null && <button onClick={() => open(item.preview!)}>README</button>}
        {item.required_count!=null && item.required_count<item.members.length && <small>{t('本次所需')} · {item.ready_count}/{item.required_count} {t('已就绪')}</small>}
        {item.members.map(member => <div key={member.path}>
          {member.preview && data.files[member.preview]!=null ? <button title={member.path} onClick={() => open(member.preview!)}>{member.label}</button> : member.label}
          <small>{member.required && `${t('本次所需')} · `}{member.expired ? t('实例已失效') : t(materialStates[member.status || ''] || '待检查')} · {size(member.size)}{member.location==='remote' && ` · ${t('沙盒')}`}{member.error && ` · ${member.error}`}</small>
        </div>)}
      </details>}
      {item.location==='remote' && !item.expired && <small>{t('沙盒临时存储 · 释放后需重新获取')}</small>}
      {(item.source || item.version || item.cache_hit || item.route?.local_seconds!=null || item.route?.remote_seconds!=null) && <details className="previous"><summary>{t('来源与版本')}</summary>
        <small>{item.source==='local' ? t('工作区已有文件') : item.source}{item.version && ` · ${item.version}`}</small>
        {item.cache_hit && <small>{t('已复用校验通过的持久缓存')}</small>}
        {(item.route?.local_seconds!=null || item.route?.remote_seconds!=null) && <small>预计：本机下载并上传 {item.route.local_seconds==null ? t('不可用') : `${item.route.local_seconds} 秒`} · 沙盒直下 {item.route.remote_seconds==null ? t('不可用') : `${item.route.remote_seconds} 秒`}</small>}
      </details>}
      {item.error && <small className="error" title={item.error}>{t(failureLabels[item.failure_code || ''] || item.error)}</small>}
    </div>)}
    {data.files['materials/manifest.json']!=null && <details className="previous"><summary>{t('更多操作')}</summary>
      <button onClick={() => open('materials/manifest.json')}>{t('材料清单与校验值')}<ChevronRight/></button>
    </details>}
  </details>
}


function CheckRecord({data,check,open}: {data:Evidence;check:Evidence['checks'][number];open:(name:string)=>void}) {
  const result = check.details
  const source = (result.evidence || result.path || '').replace(/:\d+$/, '').replaceAll('\\','/').replace(/^\.\//,'')
  const delta = result.actual != null && result.expected != null ? result.actual-result.expected : null
  const related = check.run_id ? data.runs.find(item => item.run_id===check.run_id) : undefined
  const scope = variant(related?.settings) || (related?.scope==='reduced' ? t('减量复现') : related?.scope==='full' ? t('全量复现') : '')
  const valid = related?.completion?.valid
  return <div className="check">
    {check.metric && <strong>{check.metric} </strong>}
    {check.basis && <small className="line">{t('核查依据')} · {check.basis}</small>}
    <span className={check.passed ? 'good' : 'bad'}>{check.kind === 'number' ? t('数值对比') : t('文件检查')}{check.passed ? t('通过') : t('未通过')}</span>
    {(scope || valid!=null) && <small className="line">{[scope,valid!=null && `${t('有效样本')} ${valid}${related?.original_samples ? ` / ${related.original_samples}` : ''}`].filter(Boolean).join(' · ')}</small>}
    {check.kind === 'number' && <table className="parameter-table" aria-label={check.metric || t('数值对比')}>
      <thead><tr>{['参考值','实测值','实测 − 参考','容差'].map(label => <th key={label}>{t(label)}</th>)}</tr></thead>
      <tbody><tr>{[result.expected,result.actual,delta,result.effective_tolerance].map((value,index) => <td key={index}>{value == null ? '—' : Number(value.toPrecision(10))}</td>)}</tr></tbody>
    </table>}
    {source && <button className="link" disabled={data.files[source] == null} onClick={() => open(source)}>{result.evidence || source}</button>}
    {check.kind === 'number' && result.evidence_precheck!=='verified' && <small className="line">{t('证据预检：')}{result.evidence_precheck || t('未执行')}</small>}
    {source && !data.files[source] && <small className="line">{t('当前证据文件不可用或为空')}</small>}
  </div>
}

function Verification({data,open,run}: {data:Evidence; open:(name:string)=>void; run:(id:string)=>void}) {
  if (!data.claims.length) return <p className="hint">{t('暂无验证结果')}</p>
  return <>{data.claims.map(claim => {
    const checks = data.checks.filter(check => check.claim_id===claim.id).reverse()
    const latest = new Map<string,typeof checks[number]>()
    const older = [] as typeof checks
    for (const check of checks) {
      const key = `${check.kind}:${check.kind==='file' ? check.details.path : check.metric || check.details.expected}`
      if (latest.has(key)) older.push(check)
      else latest.set(key,check)
    }
    const related = data.runs.filter(item => item.claim_ids?.includes(claim.id))
    const status = data.workflow?.deviations?.includes(claim.id) ? '与参考值有差异' : data.workflow?.results[claim.id] || '待核查'
    return <article key={claim.id} id={`claim-${claim.id}`} tabIndex={-1}>
      <strong>{data.claims.length>1 && claim.description}<small className={tone(status)}>{t(status)}</small></strong>
      {[...latest].map(([key,check]) => <CheckRecord key={key} data={data} check={check} open={open}/>)}
      {related.length>0 && <div className="related">{t('关联实验')} {related.map(item => <button key={item.run_id} className="link" onClick={() => run(item.run_id)}>{item.run_id}</button>)}</div>}
      {!!older.length && <details className="previous"><summary>{t('其他核查记录 ·')} {older.length}</summary>{older.map((check,index) => <div key={index}>
        {check.created_at && <small>{new Date(check.created_at).toLocaleString()}</small>}<CheckRecord data={data} check={check} open={open}/>
      </div>)}</details>}
    </article>
  })}</>
}



export type PanelRequest = {tab:number; focus?:string}

interface PanelProps {
  panelRequest?:PanelRequest
  session?:Session; project?:Workspace; inspection?:{data?:Evidence;error?:string}; close:()=>void; revision:number
  refresh:()=>void; choose?:()=>void; hidden?:boolean; desk?:Ref<DeskHandle>; discuss?:(prompt:string)=>void
}

export function EvidencePanel({session, project, inspection, close, revision, refresh, choose, hidden, desk, discuss, panelRequest}:PanelProps) {
  const [tab,setTab] = useState(0)
  const [focus,setFocus] = useState('')
  function navigate(next:number, id='') {
    setTab(next===1 ? 0 : next)
    setFocus(id || (next===1 ? 'goals' : ''))
  }
  useEffect(() => {
    if (panelRequest) navigate(panelRequest.tab, panelRequest.focus)
  },[panelRequest])
  useEffect(() => {
    if (!focus) return
    const card = document.getElementById(focus)
    for (let parent = card?.parentElement; parent; parent = parent.parentElement) {
      if (parent instanceof HTMLDetailsElement) parent.open = true
    }
    if (card instanceof HTMLDetailsElement) card.open = true
    card?.focus({preventScroll:true})
    card?.scrollIntoView?.({block:'nearest'})
    setFocus('')
  },[focus])
  const [grantError,setGrantError] = useState('')
  const base = project ? workspacePath(project.id) : session?.workspace ? pathFor(session.id) : ''
  const live = useRead<Evidence>(base && !inspection ? base+'/evidence' : '', 4000, revision)
  const {data,error} = inspection || live
  const reviewDisabled = !!project || !session || session.busy || session.needs_key || !!error || data?.planningVersion!==evidenceVersion || !!data?.restartRequired
  const report = data?.workflow?.finalReport ?? (data?.files[reportName] ? reportName : undefined)
  const interim = data?.workflow?.stages.some(stage => stage.key==='package' && stage.status==='阶段性报告')
  const objective = data?.contract.objective?.trim()
  const originals = data?.claims.filter(claim => !claim.parent_claim) || []
  const multiple = originals.length>1
  const goals = originals.filter(claim => multiple || claim.description.trim()!==objective || Object.keys(claim.metrics || {}).length)
  const number = (id:string) => originals.findIndex(goal => goal.id===id)+1
  const ordered = [...data?.plans || []].sort((left,right) => number(left.claim)-number(right.claim))
  function goalText(goal:Evidence['claims'][number]) {
    const metrics = Object.entries(goal.metrics || {}).map(([name,value]) => `${name}: ${value}`)
    return [goal.description.trim()!==objective && goal.description,metrics.length>0 && `${t('论文参考值')} · ${metrics.join(' / ')}`].filter(Boolean).join(' · ')
  }
  const preview = !data?.plans?.length ? data?.preflight : undefined
  const {groups,pilots,preparation} = organize(data?.runs || [])
  const pilotCount = [...pilots.values()].reduce((total,rows) => total+rows.length,0)
  const formal = groups.size
  const attemptsCount = [...groups.values()].flat().filter(run => run.scope!=='repair').length
  const coverage = Object.entries(data?.coverage || {}).filter(([,row]) => row.required)
  const activities = data?.preparation || []
  const attempts = data?.attempts || []
  const auxiliary = [...preparation.values()].reduce((total,rows) => total+rows.length,activities.length+attempts.length)
  if (!base) return <aside className="evidence">
    <header><ClipboardList/><strong>{t('复现面板')}</strong><button className="icon" title={t('隐藏复现面板')} onClick={close}><PanelRightClose/></button></header>
    <div className="details"><div className="panel-empty"><Folder/><strong>{t('尚未绑定工作区')}</strong>
      <p>{t('选择工作区后可查看复现任务、实验和证据。')}</p>
      <button className="primary" disabled={session?.busy} onClick={choose}>{t('选择工作区')}</button>
    </div></div>
  </aside>
  return <DocumentDesk base={base} files={data?.files} origin={tabs[tab]} desk={desk} hidden={hidden} close={close} refresh={refresh}>{open => <>
    <nav>{[0,2].map(index => <button className={tab === index ? 'active' : ''} key={index} onClick={() => navigate(index)}>{t(tabs[index])}</button>)}</nav>
    <div className="details" key={tab}>
      {error && <div className="error">{error}</div>}
      {tab === 0 ? <>
        <section className="summary">
          <h3>{t('任务概况')}<span className={data?.taskId ? 'good' : 'badge'}>{!data?.taskId ? t('未登记') : !data.enabled ? t('反馈已暂停') : data.binding.pushes != null ? t('会话已绑定') : t('待绑定')}</span></h3>
          <div className="root-path" title={project?.path || session?.workspace}><Folder/>{project?.name || basename(session?.workspace || '')}</div>
          <div id="goals" tabIndex={-1}>
            {objective && <p>{objective}</p>}
            {goals.length>0 && <div className="goals"><b>{t('目标')}</b>
              {goals.length===1 ? <p>{goalText(goals[0])}</p> : <ol>{goals.map(goal => {
                const plan = ordered.find(item => (item.claim_ids || [item.claim]).includes(goal.id))
                return <li id={'goal-'+goal.id} tabIndex={-1} key={goal.id}>{goalText(goal)} {plan && <button className="link" onClick={() => navigate(0,'settings-'+plan.claim)}>{t('查看设置')}</button>}</li>
              })}</ol>}
            </div>}
            {!!coverage.length && <details className="previous" open={coverage.some(([,row])=>!!row.candidate)}>
              <summary>{t('产物匹配')} {coverage.filter(([,row])=>row.produced).length}/{coverage.length} · {t('正式关联')} {coverage.filter(([,row])=>row.run).length}/{coverage.length} · {t('计划自检')} {coverage.filter(([,row])=>row.checked).length}/{coverage.length}</summary>
              {coverage.map(([goal,row]) => <p key={goal}>{goal} · {t(!row.plan ? '未建立实验计划' : !row.run ? '未关联正式运行' : row.checked ? '自检通过' : row.complete ? '待核查' : '完成量待核对')}
                {(row.run || row.candidate) && <button className="link" onClick={()=>navigate(2,row.run || row.candidate!.run)}>{row.run || row.candidate!.run}</button>}
                {row.candidate && <><br/><small>{row.candidate.path} · {t(row.associated ? '事后关联（非正式证据）' : '候选产物（哈希匹配）')}</small>
                  {!row.associated && !reviewDisabled && <button className="link" onClick={async()=>{
                    try {await api(base+'/associate-output',{digest:row.review_id});setGrantError('');refresh()} catch(error){setGrantError((error as Error).message)}
                  }}>{t('确认事后关联')}</button>}</>}
              </p>)}
              <small>{t('自检与事后关联不等于独立验证。')}</small>
            </details>}
          </div>
          {data?.compute?.closing && !data.compute.exhausted && <p className="notice">{t('即将达到预算，请优先保存进度。')}</p>}
          {data?.liveTiming && <details className="previous">
            <summary>{t('本轮耗时')} · {t(phases[data.liveTiming.phase] || data.liveTiming.phase)} · {Math.round(Object.values(data.liveTiming.phases).reduce((sum,value)=>sum+value,0))}s</summary>
            {Object.entries(data.liveTiming.phases).map(([phase,seconds])=><p key={phase}>{t(phases[phase] || phase)} · {seconds}s</p>)}
            {!!data.liveTiming.retries && <p>{t('模型重试通知')} {data.liveTiming.retries}</p>}
          </details>}
          {(!!data?.uploadGrants || data?.managedUploads) && <details className="previous">
            <summary>{t('上传授权')} · {data.managedUploads && t('受管文件已授权')} · {t('已确认文件')} {data.uploadGrants || 0}</summary>
            <small>{t('仅限当前任务和目标服务器，清单外或内容改变的原始数据需重新确认。')}</small>
            {data.uploadExpires && <p>{t('有效期至')} {new Date(data.uploadExpires*1000).toLocaleString()}</p>}
            {!!data.uploadFiles?.length && <details><summary>{t('查看授权清单')}</summary><pre>{data.uploadFiles.join('\n')}</pre></details>}
            <button className="link" onClick={async () => {
            try {await api(base+'/uploads/revoke',{}); setGrantError(''); refresh()} catch (error) {setGrantError((error as Error).message)}
          }}>{t('撤销任务上传授权')}</button></details>}
          {grantError && <p className="error">{grantError}</p>}
          {preview && <div className="preflight">
            <p>{preview.status==='blocked' ? t('当前不可行') : preview.status==='needs_pilot' ? t('需试运行') : preview.status==='needs_download' ? t('等待材料') : t('预计规模')} · {preview.work_unit==='fixed' ? t('固定工作量') : `${preview.planned_samples}/${preview.samples} ${preview.work_unit && preview.work_unit!=='samples' ? preview.work_unit : t('条')}`}</p>
            <PlanInputs plan={preview}/>
            {preview.reasons.map(reason => <p key={reason}>{t(reason)}</p>)}
            {preview.full_work_seconds != null && <small>{t('全量计算估计 ·')} {Math.ceil(preview.full_work_seconds/60)} {t('分钟 ·')} {preview.estimate_basis==='pilot' ? t('试运行实测') : preview.estimate_basis==='history' ? t('历史记录') : t('假设吞吐，未经实测')}</small>}
          </div>}
          {data?.blocked && (!session || !data.blockDigest || project) && <p className="notice">{t('阻塞原因：')}{data.blocked}</p>}
          {!data?.blocked && data?.waiting==='waiting_budget' &&
            <p className="notice">{t('本轮材料获取时间已用完。发送“继续”可接着准备，不消耗实验预算。')}</p>}
          <div className="counts">{[formal,pilotCount,auxiliary].map((count,index) => <button key={index} onClick={() => navigate(2,['','pilots','preparation'][index])}><b>{count}</b>{[t('正式实验'),t('试运行'),t('辅助记录')][index]}</button>)}</div>
          <button className="report-link" onClick={() => navigate(3)}><Files/>{t('产物')}<ChevronRight/></button>
          {report && <button className="report-link" onClick={() => open(report)}><FileText/>{t(interim ? '查看阶段性报告' : '查看复现报告')}<ChevronRight/></button>}
        </section>
        {(data?.downloadRequests ?? data?.materials)?.map(item => item.review && <DownloadCard key={item.review.digest} item={item} base={base} workspace={session?.workspace_id || undefined} readonly={reviewDisabled} refresh={refresh} discuss={discuss}/>)}
        {data?.workflow && <Workflow workflow={data.workflow} materials={!!data.materials?.length} report={report} navigate={navigate} open={open}
          verification={<Verification data={data} open={open} run={id => navigate(2,id)}/>}/>}
        {data && !!ordered.length && <div id="settings" tabIndex={-1}>
          {multiple && <h3>{t('实验计划')}</h3>}
          {multiple && data.portfolio && !!(data.portfolio.pending.length || data.portfolio.issues.length) && <Portfolio key={data.portfolio.digest} summary={data.portfolio} plans={ordered} base={base} readonly={reviewDisabled} workspace={session?.workspace_id || undefined} refresh={refresh}/>}
          {ordered.map(plan => {
            const goal = originals.find(item => item.id===plan.claim)
            const run = data.runs.find(item => item.plan_id===plan.plan_id)
            const active = data.runs.find(item => item.status==='running' && item.returncode==null && (item.plan_id===plan.plan_id || item.parent_claim===plan.claim))
            const card = <PlanCard key={plan.preview_sha256 ?? plan.plan_id} plan={plan} run={run} base={base} readonly={reviewDisabled} workspace={session?.workspace_id || undefined} refresh={refresh}/>
            if (!multiple || !goal) return card
            const state = active ? (active.scope==='explore' ? '方法探索' : active.scope==='pilot' ? '试运行' : '运行中') : plan.status==='blocked' ? '不可执行' : plan.status==='needs_approval' ? '待确认' : plan.waiting_for?.length ? '等待前置目标' : plan.status==='needs_pilot' ? '需试运行' : plan.status==='needs_download' ? '等待材料' : !run ? '可执行' : run.returncode==null ? '待归档' : run.returncode!==0 || run.cancelled || run.timed_out ? '执行失败' : run.completion?.status==='complete' ? '执行完成' : '完成量待核对'
            return <details className="trial" id={'settings-'+goal.id} tabIndex={-1} key={plan.plan_id} open={!!active || ['needs_approval','blocked'].includes(plan.status)}>
              <summary><span>{t('目标')} {(plan.claim_ids || [goal.id]).map(number).join(' / ')} · {goal.title || goal.description.slice(0,60)}</span><span className="badge">{t(state)}</span></summary>
              {Object.entries(plan.goal_outputs || {}).map(([id,output]) => <p key={id}>{id} → {output.path}{output.key && ':'+output.key}</p>)}
              <div className="run-actions goal-nav">
                <button className="link" onClick={() => navigate(0,'goal-'+goal.id)}>← {t('查看目标')}</button>
                {run && <button className="link" onClick={() => navigate(2,run.run_id)}>{t('查看实验')} →</button>}
              </div>
              {!!goal.depends_on?.length && <div className="run-bar">{t('前置目标')}{goal.depends_on.map(id => <button className="link" key={id} onClick={() => navigate(0,'goal-'+id)}>{t('目标')} {number(id)}</button>)}</div>}
              {card}
            </details>
          })}
        </div>}
        {data && <Materials data={data} open={open}/>}
        {(!session || !data?.taskId) && <p className="hint"><Activity/>{!session ? t('当前为只读预览。发送首条消息后才会创建会话。') : t('发送明确的复现请求后，Claude 将通过插件登记任务。')}</p>}
      </> : tab===2 ? <>
        {data && <Progress data={data}/>}
        <h3>{t('正式实验 ·')} {formal}</h3>
        {!!formal && <small className="hint">{attemptsCount} {t('次运行')}</small>}
        {!formal && <p className="hint">{t('暂未开始正式实验')}</p>}
        {data && <section className="trial-groups">
          <TrialGroups list={groups} section="formal" data={data} base={base} refresh={refresh} open={open} claim={id => navigate(1,'claim-'+id)}/>
          <h3 id="pilots" tabIndex={-1}>{t('试运行 ·')} {pilotCount}</h3>
          <TrialGroups list={pilots} section="pilot" data={data} base={base} refresh={refresh} open={open} claim={id => navigate(1,'claim-'+id)}/>
          <h3 id="preparation" tabIndex={-1}>{t('辅助记录 ·')} {auxiliary}</h3>
          {attempts.length>0 && <details className="previous"><summary>{t('未采用的获取记录 ·')} {attempts.length}</summary>
            {attempts.map(item => <p key={item.path}>{item.path}<small title={item.error}>{t(failureLabels[item.failure_code || ''] || item.error || '')}</small></p>)}
          </details>}
          {activities.length>0 && <details>
            <summary>{t('复现材料')} · {activities.length} · {Math.ceil(activities.reduce((sum,item) => sum+item.seconds,0))} {t('秒')}</summary>
            {activities.map((item,position) => <p key={position}>{new Date(item.started_at*1000).toLocaleTimeString()} · {t(preparationLabels[item.action] || item.action)} · {item.seconds} {t('秒')} · {item.success ? t('完成') : t('失败')}</p>)}
          </details>}
          <TrialGroups list={preparation} section="support" data={data} base={base} refresh={refresh} open={open} claim={id => navigate(1,'claim-'+id)}/>
        </section>}
        <button className="report-link" onClick={() => navigate(3)}><Files/>{t('产物')}<ChevronRight/></button>
      </> : <>
        <h3>{t('产物')}<button className="link" onClick={() => navigate(0)}>{t('返回总览')}</button></h3>
        {data && (Object.keys(data.files).length ? <Artifacts data={data} open={open}/> : <p className="hint">{t(blank[3])}</p>)}
      </>}
    </div>
  </>}</DocumentDesk>
}
