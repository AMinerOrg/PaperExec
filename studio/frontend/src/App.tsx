import { useEffect, useRef, useState } from 'react'
import { ChevronDown, ChevronRight, PanelLeft, PanelRight, X } from 'lucide-react'
import { api, basename, Evidence, evidenceVersion, pathFor, Session, useRead, Workspace, workspacePath } from './shared'
import { DeskHandle } from './Documents'
import { DisplayMode } from './Process'
import { NewSession, SwitchWorkspace } from './Workspace'
import { Sidebar } from './Sidebar'
import { Chat, ClaudeMark } from './Chat'
import { EvidencePanel, PanelRequest } from './Evidence'
import { variant } from './Planning'
import { HostSettings, Selection } from './Settings'
import { languageRequest, useLanguage, t } from './i18n'

export function App() {
  useLanguage()
  const [id,setId] = useState(localStorage.getItem('paper-session') || '')
  const [revision,setRevision] = useState(0)
  const [dialog,setDialog] = useState<{initial?:string; session?:Session; excerpt?:string; addOnly?:boolean}>()
  const [switching,setSwitching] = useState<{target?:Workspace; excerpt:string; session:Session}>()
  const [project,setProject] = useState<Workspace>()
  const [selection,setSelection] = useState<Selection>({model:'',effort:''})
  const [creating,setCreating] = useState(false)
  const [opening,setOpening] = useState('')
  const [hostOpen,setHostOpen] = useState(false)
  const [drafts,setDrafts] = useState<Record<string,string>>({})
  const [left,setLeft] = useState(innerWidth > 820)
  const [managing,setManaging] = useState(false)
  const [right,setRight] = useState(innerWidth > 1080)
  const [verbose,setVerbose] = useState(localStorage.getItem('paper-verbose')==='true')
  const desk = useRef<DeskHandle>(null)
  const [panelRequest,setPanelRequest] = useState<PanelRequest>()
  const [preview,setPreview] = useState(false)
  const [error,setError] = useState('')
  const {data, error: serviceError} = useRead<Session[]>('/api/sessions', 8000, revision)
  const {data:workspaces = [],error:workspaceError} = useRead<Workspace[]>('/api/workspaces', 15000, revision)
  const current = data?.find(row => row.id === id && !row.archived)
  const refresh = () => setRevision(value => value+1)
  const key = current?.id || ''
  const draftProject = !id ? project : undefined
  const path = current?.workspace || draftProject?.path || ''
  const selected = workspaces.find(item => item.path===path) || draftProject
  const panel = path ? right : preview
  const recent = workspaces.filter(item => item.available).sort((first,second) => second.last_used_at-first.last_used_at).slice(0,4)
  const source = draftProject ? workspacePath(draftProject.id) : current?.workspace ? pathFor(current.id) : ''
  const inspection = useRead<Evidence>(source ? source+'/evidence' : '', draftProject ? 0 : 4000, revision)
  const outdated = !!inspection.data && (inspection.data.planningVersion!==evidenceVersion || inspection.data.restartRequired)
  const pendingPlan = current && !outdated && !inspection.error && inspection.data?.plans?.find(plan =>
    plan.status==='needs_approval' && (!plan.deadline || plan.deadline*1000>Date.now()))
  const pendingDownload = current && !outdated && !inspection.error && (inspection.data?.downloadRequests ?? inspection.data?.materials)?.find(item => item.review && item.review.allowed==null)?.review
  function showPanel(request:PanelRequest) {
    togglePanel(true); desk.current?.open(''); setPanelRequest(request)
  }
  function discussGoal(prompt:string) {
    if (innerWidth<=1080 || document.querySelector('.evidence.expanded')) togglePanel(false)
    setDrafts(previous => ({...previous,[key]:[previous[key],prompt].filter(Boolean).join('\n')}))
    requestAnimationFrame(() => document.querySelector<HTMLTextAreaElement>('.composer textarea')?.focus())
  }
  function openWorkspace(excerpt?:string) {
    setDialog({session:current?.workspace ? undefined : current,excerpt})
  }
  function choose(target?:Workspace, excerpt='') {
    if ((target?.path || '')===path) return
    if (!current) {
      setProject(target); setPreview(false)
      setSelection(previous => ({model:previous.model,effort:previous.effort}))
    } else if (current.workspace) {
      setSwitching({session:current,target,excerpt})
    } else if (target) setDialog({initial:target.path,session:current,excerpt})
  }
  function togglePanel(show: boolean) {
    if (path) setRight(show)
    else setPreview(show)
  }
  function select(value: string) {
    setPanelRequest(undefined)
    setManaging(false)
    setOpening('')
    if (!value) setSelection({model:'',effort:''})
    setId(value); setPreview(false); setProject(undefined); localStorage.setItem('paper-session',value)
    if (innerWidth <= 820) setLeft(false)
  }
  function fresh(target?:Workspace,summary='') {
    select(''); setProject(target)
    setDrafts(previous => ({...previous,'':summary}))
    setSwitching(undefined)
  }
  function created(value:string, summary?:string) {
    setDrafts(previous => ({...previous,[value]:[summary,previous[value]].filter(Boolean).join('\n\n')}))
    setDialog(undefined); refresh(); select(value)
  }
  function added(workspace:Workspace) {
    setDialog(undefined); refresh()
    if (!dialog?.addOnly) choose(workspace,dialog?.excerpt)
  }
  async function start(text:string) {
    if (creating) return
    setCreating(true)
    try {
      const result = await api<{id:string}>('/api/sessions', {text,...selection,workspace_id:draftProject?.id,...languageRequest()})
      setDrafts(previous => ({...previous,'':''}))
      setSelection({model:'',effort:''})
      refresh(); select(result.id); setOpening(result.id)
    } catch (error) {setError((error as Error).message)}
    finally {setCreating(false)}
  }
  useEffect(() => {
    if (!data || !id) return
    if (current) {
      if (opening) setOpening('')
      return
    }
    if (opening===id) return
    setId(''); localStorage.removeItem('paper-session')
    setDialog(undefined); setSwitching(undefined); setHostOpen(false)
    setSelection({model:'',effort:''})
    setDrafts(previous => {
      const remaining = {...previous}
      delete remaining[id]
      return remaining
    })
  }, [id, data, current, opening])
  useEffect(() => {
    if (!error) return
    const timeout = setTimeout(() => setError(''), 6000)
    return () => clearTimeout(timeout)
  },[error])
  return <div className="app">
    {left && <><button className="left-shade" aria-label={t('收起侧栏')} onClick={() => setLeft(false)}/><Sidebar key={String(managing)} managing={managing} done={() => setManaging(false)} sessions={data || []} workspaces={workspaces} current={current} selectedPath={path} select={select} create={fresh} add={() => setDialog({addOnly:true})} notify={setError} refresh={refresh} online={!!data && !serviceError}/></>}
    <div className="center">
      <header className="top"><button className="icon" title={t('切换会话列表')} onClick={() => setLeft(!left)}><PanelLeft/></button>
        <div className="crumb">{(current || path) && <><span title={path}>{path ? selected?.name || basename(path) : t('普通会话')}</span><ChevronRight/></>}<strong>{current?.title || t('新会话')}</strong></div>
        <button className="provider" title={t('宿主与模型服务')} onClick={() => setHostOpen(true)}><ClaudeMark/>Claude Code{current?.base_url && <small>{current.needs_key ? t('需补充 Key') : t('自定义连接')}</small>}<ChevronDown/></button>
        <DisplayMode verbose={verbose} change={value => {setVerbose(value);localStorage.setItem('paper-verbose',String(value))}}/>
        {pendingDownload ? <button className="link" onClick={() => showPanel({tab:0,focus:pendingDownload.digest})}>{t('材料下载待确认')}</button>
          : pendingPlan && <button className="link" onClick={() => showPanel({tab:0,focus:pendingPlan.plan_id})}>{pendingPlan.full_fallback ? t('全量受限 · 查看方案') : t('实验设置待确认')}</button>}
        {!panel && <button className="icon" title={t('打开复现面板')} onClick={() => togglePanel(true)}><PanelRight/></button>}
      </header>
      {outdated && <div role="alert" className="notice">{t('工作台已更新，后台仍为旧版。请等待当前任务结束，重启 studio.py 后刷新页面。')}</div>}
      {current && !inspection.error && inspection.data?.compute?.exhausted && <div className="notice" role="status">{t('实验预算已用完 · 已计时')} {Math.ceil(inspection.data.compute.used)} {t('秒。可继续整理结果或增加总预算。')}
        <button className="link" onClick={() => showPanel({tab:2})}>{t('查看实验记录')}</button></div>}
      {pendingPlan && <div className="notice" role="status">
        {pendingPlan.samples===pendingPlan.planned_samples ? variant(pendingPlan.settings) || t('实验设置待确认') :
          `${t('原始')} ${pendingPlan.samples} ${t('条')} → ${t('建议')} ${pendingPlan.planned_samples} ${t('条')}`}
        {pendingPlan.reasons[0] && ` · ${t(pendingPlan.reasons[0])}`}
        <button className="link" onClick={() => showPanel({tab:0,focus:pendingPlan.plan_id})}>{t('核对方案并决定')}</button></div>}
      <Chat key={`${key}:${current?.workspace}`} session={current} draft={drafts[key] || ''} change={text => setDrafts(previous => ({...previous,[key]: text}))}
        uploadTask={!inspection.error && !inspection.data?.managedUploads ? inspection.data?.taskId : undefined}
        create={openWorkspace} selection={selection} choose={setSelection} start={start} pendingStart={creating || (!!id && !current)} refresh={refresh} notify={setError}
        verbose={verbose} files={inspection.data?.files} openFile={name => {togglePanel(true);desk.current?.open(name)}}
        blocker={!outdated && !inspection.error && inspection.data?.blocked && inspection.data.blockDigest ? {reason:inspection.data.blocked,digest:inspection.data.blockDigest,scoped:!!inspection.data.blockedClaims?.length} : undefined}
        runs={inspection.error ? [] : inspection.data?.runs} viewExperiments={() => showPanel({tab:2})}
        workspaces={workspaces} recent={recent} path={path} switchTo={choose} manage={() => {setLeft(true); setManaging(true)}} hasTask={!!inspection.data?.taskId} projectError={draftProject ? inspection.error : undefined}/>
    </div>
    {panel && <button className="right-shade" aria-label={t('收起复现面板')} onClick={() => togglePanel(false)}/>}
    {(panel || source) && <EvidencePanel key={source} desk={desk} panelRequest={panelRequest} hidden={!panel} discuss={discussGoal} session={current} project={draftProject} inspection={inspection} close={() => togglePanel(false)} revision={revision} refresh={refresh} choose={() => openWorkspace()}/>}
    {dialog && <NewSession initial={dialog.initial || ''} session={dialog.session} recent={dialog.addOnly ? [] : recent.map(item => item.path)} excerpt={dialog.excerpt} addOnly={dialog.addOnly} close={() => setDialog(undefined)} created={created} added={added}/>}
    {switching && <SwitchWorkspace {...switching} current={switching.session} close={() => setSwitching(undefined)} confirm={summary => fresh(switching.target,summary)}/>}
    {hostOpen && <HostSettings key={key} session={current} close={() => setHostOpen(false)} refresh={refresh}/>}
    {(error || serviceError || workspaceError) && <div className="toast">{error || '无法连接本地服务，正在重试…'}<button className="icon" onClick={() => setError('')}><X/></button></div>}
  </div>
}

