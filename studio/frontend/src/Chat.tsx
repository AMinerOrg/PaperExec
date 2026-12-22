import { memo, useEffect, useMemo, useRef, useState } from 'react'
import { ArrowUp, ArrowUpRight, Check, CircleAlert, FileChartColumn, FileText, FolderOpen, LoaderCircle, Play, RotateCcw, ShieldCheck, Terminal, X } from 'lucide-react'
import { api, basename, confirmedEnter, Modal, pathFor, RichText, Run, Session, Workspace } from './shared'
import { RunBar, runningJob, StopTurn } from './RunControls'
import { EventItem, phases, Process, segments } from './Process'
import { WorkspaceSelector } from './Workspace'
import { Selection, SessionControls } from './Settings'
import { Planning } from './Planning'

import { languageRequest, t } from './i18n'

interface RequestItem {id: string; name: string; text: string; upload?: boolean; questions: {question: string; options: {label: string}[]}[]}

const prompts = [
  {title: '收集复现材料', icon: FolderOpen, text: '请先检查工作区已有材料，查找并下载以下论文和对应作者代码，整理来源与版本。若有多个候选请先和我确认，暂不启动实验。论文名称、arXiv 或 GitHub 链接：'},
  {title: '复现论文结果', icon: Play, text: '请阅读工作区中的论文和作者代码，帮我复现论文中指定的表格或图。先和我确认复现目标，再开始实验。'},
  {title: '分析评测代码', icon: FileChartColumn, text: '请对照论文与仓库代码，梳理评测入口、数据划分和指标计算方式，暂时不要执行实验。'},
  {title: '检查实验环境', icon: Terminal, text: '请检查项目的依赖、数据和运行环境，列出缺少的条件。不要安装依赖或运行实验。'},
]

const resumePrompts = [
  {title: '接续已有任务', icon: RotateCcw, text: '请使用 PaperExec 的 resume 接续此工作区的复现任务，先检查已有实验和证据，再建议下一步，不要重复运行实验。'},
  {title: '查看实验进度', icon: Terminal, text: '请梳理工作区的复现目标、实验进度和待核查项，不启动新实验。'},
  {title: '分析已有结果', icon: FileChartColumn, text: '请对照论文分析已有实验结果，标明已经核查的证据和仍有差异的部分。'},
]

const discussionPrompts = [
  {title: '分析论文', icon: FileChartColumn, text: '请根据我接下来粘贴的论文内容，解释核心方法、实验设计和主要结论。'},
  {title: '评估可行性', icon: ShieldCheck, text: '请帮我评估复现这篇论文需要的数据、算力和时间，先和我确认已有条件。'},
  {title: '制定复现计划', icon: Play, text: '请和我一起制定复现计划，明确目标指标、最小实验和验收标准。'},
]

export function ClaudeMark() {
  return <svg viewBox="0 0 24 24" className="claude" aria-hidden>{Array.from({length: 13}, (_, index) =>
    <path key={index} d={`M12 12 L${11.6 + (index%3)*.4} ${index%2 ? 2 : 1}`} transform={`rotate(${index*360/13} 12 12)`} stroke="currentColor" strokeWidth="2.4" strokeLinecap="round"/>)}</svg>
}

function Landscape() {
  return <svg className="terrain" viewBox="0 0 500 140" aria-hidden>
    <defs>
      <linearGradient id="ink"><stop stopColor="#8770e6" stopOpacity="0"/><stop offset=".25" stopColor="#977cf4"/><stop offset=".64" stopColor="#6245db"/><stop offset="1" stopColor="#8daafa" stopOpacity="0"/></linearGradient>
      <radialGradient id="haze"><stop stopColor="#cbbafe" stopOpacity=".4"/><stop offset="1" stopColor="#ded7ff" stopOpacity="0"/></radialGradient>
    </defs>
    <ellipse cx="250" cy="79" rx="231" ry="63" fill="url(#haze)"/>
    {Array.from({length: 34}, (_, index) => {
      const depth = index/33
      const line = Array.from({length: 151}, (_, point) => {
        const x = point/150
        const peak = (center: number, width: number) => Math.exp(-(((x-center)/width)**2))
        const y = 92 + 34*depth - (38-17*depth)*peak(.32-.08*depth,.098) - (79-64*depth)*peak(.545+.11*depth,.095+depth*.04) - (19+6*depth)*peak(.74+.06*depth,.082) + 5*Math.sin(x*27+depth*5)
        return `${point ? 'L' : 'M'}${(x*500).toFixed(1)},${y.toFixed(1)}`
      }).join('')
      return <path d={line} key={index} stroke="url(#ink)" opacity={.75-depth*.48} strokeWidth=".95" fill="none"/>
    })}
    <path d="M272 7V123M166 31V115M368 45V121" stroke="#a294db" strokeDasharray="2 4" opacity=".6"/>
    {[[272,21],[166,51],[368,70]].map(([x,y]) => <circle key={x} cx={x} cy={y} r="3.5" stroke="white" fill="#7753dd"/>)}
  </svg>
}

const landscape = <Landscape/>
const activities:Record<string,string> = {recovering:'正在接续中断的会话…',limited:'模型服务限流，等待恢复…',retry:'正在重试模型请求…',preflight:'正在检查 SSH 执行环境…'}

function Working({label}:{label:string}) {
  const [seconds,setSeconds] = useState(0)
  useEffect(() => {
    const started = Date.now()
    const timer = window.setInterval(() => setSeconds(Math.floor((Date.now()-started)/1000)),1000)
    return () => window.clearInterval(timer)
  },[])
  return <small className="working" role="status"><LoaderCircle className="spin"/><span>{t(label)}</span>{seconds>0 && <span aria-hidden="true">{seconds}s</span>}</small>
}

function Approval({request, reply}: {request: RequestItem; reply: (message: object) => void}) {
  const [answers, setAnswers] = useState<Record<string,string>>({})
  return <div className="approval"><strong><ShieldCheck/>{request.questions.length ? t('Claude 需要补充信息') : `${t('允许 Claude 使用')} ${t(request.name)}?`}</strong>
    {request.questions.length ? request.questions.map(item => <label key={item.question}>{item.question}
      <small>{item.options?.map(option => option.label).join(' / ')}</small>
      <input value={answers[item.question] || ''} onChange={event => setAnswers({...answers, [item.question]: event.target.value})}/>
    </label>) : <pre>{request.text}</pre>}
    {request.upload && <small>{t('授权覆盖本次清单、任务生成的受管脚本、配置、依赖清单和插件获取的公开文件。其他文件或外部修改需重新确认，最长 24 小时，可在总览撤销。')}</small>}
    <footer><button className="outline" onClick={() => reply({allow:false})}><X/>{t('拒绝')}</button>
      {request.upload && <button className="outline" onClick={() => reply({allow:true,task:true})}>{t('允许本次复现')}</button>}
      <button className="primary" disabled={request.questions.some(item => !answers[item.question]?.trim())} onClick={() => reply({allow:true, answers})}><Check/>{request.questions.length ? t('发送回答') : t('允许一次')}</button></footer>
  </div>
}

const Message = memo(function Message({item,files,open}: {item: EventItem; files?:Record<string,number>; open?:(name:string)=>void}) {
  if (item.type === 'user') return <div className="user-message">{item.text}</div>
  if (item.type === 'upload_review') return <small className="hint">{t('上传授权')} · {t(({task:'允许本次复现',once:'允许一次',denied:'拒绝',cancelled:'取消'} as Record<string,string>)[item.text] || item.text)} · {t('本批待确认')} {item.batch} · {t('后续待确认')} {item.additional} · {item.seconds}s</small>
  if (item.type === 'assistant') {
    const text = item.text.replaceAll('\\','/')
    const links = files && open ? Object.keys(files).filter(name => {
      const offset = text.indexOf(name)
      if (offset<0) return false
      const before = text[offset-1] || ''
      const after = text[offset+name.length] || ''
      return !/[\w-]/.test(before) && !/[\w/-]/.test(after) && !(after==='.' && /\w/.test(text[offset+name.length+1] || ''))
    }) : []
    return <div className="assistant"><strong><ClaudeMark/>Claude</strong><RichText text={item.text}/>
      {item.timing && <small className="hint">{t('本轮累计 · 工具')} {item.timing.tools}s · {t('响应与其他等待')} {item.timing.other}s</small>}
      {item.timing?.phases && <details className="hint"><summary>{t('查看耗时明细')}</summary>
        {Object.entries(item.timing.phases).map(([phase,seconds]) => `${t(phases[phase] || phase)} ${seconds}s`).join(' · ')}
        {!!item.timing.retries && <p>{t('模型重试通知')} {item.timing.retries}</p>}
      </details>}
      {links.length > 0 && <div className="file-cards">{links.map(name => <button key={name} title={name} onClick={() => open?.(name)}><FileText/>{basename(name)}<ArrowUpRight/></button>)}</div>}
    </div>
  }
  return <div className={item.type === 'error' ? 'error' : 'notice'}><CircleAlert/>{item.text}</div>
})

export function Chat({session, draft, change, create, refresh, notify, selection, choose, start, pendingStart, verbose=false, files, openFile,
  workspaces=[], recent=[], path=session?.workspace || '', switchTo, manage, hasTask, uploadTask, projectError, runs=[], viewExperiments, blocker}: {
  session?: Session; draft: string; change: (text: string) => void; create: (excerpt?: string) => void; refresh: () => void; notify: (error: string) => void
  verbose?:boolean; files?:Record<string,number>; openFile?:(name:string)=>void
  selection?: Selection; choose?: (selection: Selection) => void; start?: (text: string) => void; pendingStart?: boolean
  workspaces?:Workspace[]; recent?:Workspace[]; path?:string; switchTo?:(target?:Workspace,excerpt?:string)=>void
  manage?:()=>void; hasTask?:boolean; uploadTask?:string; projectError?:string
  runs?:Run[]; viewExperiments?:()=>void
  blocker?:{reason:string;digest:string;scoped?:boolean}
}) {
  const [review,setReview] = useState('')
  const [grant,setGrant] = useState('')
  const [items, setItems] = useState<EventItem[]>([])
  const workspace = workspaces.find(item => item.path===path)
  const {entries,turn} = useMemo(() => segments(items),[items])
  const [partial, setPartial] = useState('')
  const [busy, setBusy] = useState(false)
  const [activity,setActivity] = useState('')
  const [recovery,setRecovery] = useState<{category:string; last_success?:string; pending:string[]; review_runs?:boolean}>()
  const [turnId,setTurnId] = useState<string>()
  const owned = runs.filter(run => runningJob(run) && turnId && session?.workspace_id && run.origin?.source==='studio'
    && run.origin.turn_id===turnId && run.origin.session_id===session.id && run.origin.workspace_id===session.workspace_id)
  const [connected, setConnected] = useState(false)
  const [requests, setRequests] = useState<RequestItem[]>([])
  const socket = useRef<WebSocket | null>(null)
  const history = useRef<HTMLDivElement>(null)
  const follow = useRef(true)
  const area = useRef<HTMLTextAreaElement>(null)
  const pending = useRef('')
  useEffect(() => {
    if (!session) return
    let closed = false
    let retry: number
    const connect = () => {
      const ws = new WebSocket(`ws://${location.host}${pathFor(session.id)}/chat`)
      socket.current = ws
      ws.onmessage = event => {
        if (closed) return
        const data = JSON.parse(event.data)
        switch(data.type) {
          case 'history':
            setRecovery(data.recovery)
            setActivity(data.activity || '')
            if (pending.current) {
              if (!data.items.some((item: EventItem) => item.type === 'user' && item.text === pending.current.trim())) change(pending.current)
              pending.current = ''
            }
            setTurnId(data.turnId); setItems(data.items); setPartial(data.partial); setBusy(data.busy); setRequests(data.requests); setConnected(true); break
          case 'delta': setPartial(text => text + data.text); break
          case 'activity': setActivity(data.text); break
          case 'busy': setActivity(''); setRecovery(data.recovery); setTurnId(data.turnId); setBusy(data.value); refresh(); break
          case 'workspace': refresh(); break
          case 'permission': setRequests(list => [...list, data]); break
          case 'resolved': setRequests(list => list.filter(item => item.id !== data.id)); break
          case 'warning': notify(data.text); if (pending.current) change(pending.current); pending.current = ''; break
          default:
            if (data.type === 'assistant') setPartial('')
            if (data.type === 'user') pending.current = ''
            setItems(list => [...list, data])
        }
      }
      ws.onclose = () => {
        if (closed) return
        setConnected(false)
        retry = window.setTimeout(connect, 2000)
      }
    }
    connect()
    return () => {closed = true; clearTimeout(retry); socket.current?.close()}
  }, [session?.id])
  useEffect(() => {
    const node = history.current
    if (node && follow.current) node.scrollTop = node.scrollHeight
  }, [partial, items, requests, busy])
  useEffect(() => {
    if (!area.current) return
    area.current.style.height = 'auto'
    area.current.style.height = Math.min(Math.max(56,area.current.scrollHeight),190) + 'px'
  }, [draft])
  function send(message: object) {
    if (socket.current?.readyState !== WebSocket.OPEN) {notify(t('会话正在重连')); return false}
    socket.current.send(JSON.stringify(message))
    return true
  }
  function submit() {
    if (!draft.trim() || busy || pending.current || pendingStart || projectError) return
    if (!session) return start?.(draft.trim())
    if (session.needs_key) return notify('请在右上角 Claude Code 中重新填写 API Key 或恢复本机配置。')
    follow.current = true
    if (send({type:'prompt',text:draft.trim(),...languageRequest()})) {pending.current = draft; change('')}
  }
  function excerpt() {
    return items.filter(item => item.type === 'user' || item.type === 'assistant').slice(-2)
      .map(item => `${item.type === 'user' ? '我' : 'Claude'}：${item.text.slice(0, 2000)}`).join('\n\n')
  }
  return <main>
    <div className="scroll" ref={history} onScroll={event => {
      const node = event.currentTarget
      follow.current = node.scrollHeight - node.scrollTop - node.clientHeight < 90
    }}>
      {!items.length ? <div className="welcome">
        {landscape}
        <h1>{hasTask ? t('继续之前的复现工作？') : path ? t('想复现哪一项结果？') : t('今天想研究什么？')}</h1>
        <p>{hasTask ? t('已发现复现记录。选择工作区不会自动接续或重跑实验。') : path ? t('描述目标，或从下方选择一个起点。') : t('直接讨论论文或制定计划。要读取本地文件或执行实验，请先选择工作区。')}</p>
        <div className="starters">{(hasTask ? resumePrompts : path ? prompts : discussionPrompts).map(({title,icon: Icon,text}) => <button key={title} onClick={() => {change(t(text)); area.current?.focus()}}><Icon/>{t(title)}<ArrowUpRight/></button>)}</div>
        {!session && !path && !!recent.length && <div className="quick-projects"><small>{t('最近工作区')}</small>{recent.map(item => <button key={item.id} title={item.path} onClick={() => switchTo?.(item)}><FolderOpen/><span>{item.name}</span></button>)}</div>}
      </div> : <div className="messages">
        {entries.map(entry => 'message' in entry ? <Message key={entry.index} item={entry.message} files={files} open={openFile}/> :
          <Process key={entry.index} operations={entry.operations} live={busy && turn===entry.turn} verbose={verbose}/>)}
        {partial && <div className="assistant"><strong><ClaudeMark/>Claude</strong><RichText text={partial}/></div>}
        {busy && !requests.length && (activity || !entries.some(entry => 'operations' in entry && entry.turn===turn && entry.operations.some(op => !op.output))) &&
          <Working key={`${turnId}:${activity}:${!!partial}`} label={activities[activity] || (partial ? '正在输出响应…' : '等待模型响应…')}/>}
      </div>}
    </div>
    <div className="compose-wrap">
      {recovery && !busy && !blocker && <div className="notice" role="status">
        <strong>{t(recovery.category==='restart' ? '上轮未正常结束' : '会话异常暂停')}</strong>
        {recovery.last_success && <span>{t('上次成功')}：{recovery.last_success}</span>}
        {!!recovery.pending.length && <span>{t('结果未确认')}：{recovery.pending.join('、')}</span>}
        {recovery.review_runs && <span>{t('请先核对后台实验')}</span>}
        {session?.workspace && !draft && <button className="link" onClick={() => {
          change(t('请先核对上次中断前的文件、实验和未确认操作，再从中断点继续。不要重复提交实验；大文件请使用预览。'))
          area.current?.focus()
        }}>{t('填写接续请求')}</button>}
      </div>}
      {session?.workspace && blocker && !busy && <div className="notice">
        {blocker.scoped ? <details><summary>{t('原目标受限')}</summary>{blocker.reason}</details> : <><strong>{t('任务受阻')}</strong> · {blocker.reason}</>}
        <button className="link" disabled={!connected || session.needs_key} onClick={() => setReview(blocker.digest)}>{t('恢复任务')}</button>
        {review===blocker.digest && <Modal title={t('确认恢复任务？')} close={() => setReview('')}>
          <p>{blocker.reason}</p><p>{t('确认后将发送恢复请求，复查材料、环境和预算，仅在已有授权范围内继续。')}</p>
          <footer><button onClick={() => setReview('')}>{t('暂不恢复')}</button>
            <button className="primary" disabled={!connected || session.needs_key} onClick={() => {
              if (send({type:'resume_task',digest:review,...languageRequest()})) setReview('')
            }}>{t('确认恢复任务')}</button></footer>
        </Modal>}
      </div>}
      {session?.workspace && viewExperiments && <RunBar runs={runs} base={pathFor(session.id)} view={viewExperiments} refresh={refresh}/>}
      {requests.map(request => <Approval key={request.id} request={request} reply={answer => send({type:'permission',id:request.id,...answer})}/>)}
      {session && workspace?.environment==='ssh' && workspace.ssh_target && uploadTask && !requests.length && <div className="footnote">
        <button className="link" onClick={() => setGrant(uploadTask+workspace.ssh_target)}>{t('预授权 SSH 受管文件')}</button>
        {grant===uploadTask+workspace.ssh_target && <Modal title={t('提前授权本次 SSH 上传')} close={() => setGrant('')}>
          <p>{workspace.name} · {workspace.path}</p>
          <p>{t('仅允许本任务生成的受管代码、配置、依赖清单和插件获取的公开文件上传至当前 SSH 服务器。其他文件仍需确认，最长 24 小时，可在总览撤销。')}</p>
          <footer><button onClick={() => setGrant('')}>{t('取消')}</button><button className="primary" onClick={async () => {
            try {
              await api(pathFor(session.id)+'/uploads/grant',{task_id:uploadTask,workspace_id:workspace.id,target:workspace.ssh_target})
              setGrant('');refresh()
            } catch (error) {notify((error as Error).message)}
          }}>{t('允许本次复现')}</button></footer>
        </Modal>}
      </div>}
      {session?.needs_key && <div className="notice">该会话的临时 Key 已失效。请点击右上角 Claude Code 重新配置连接。</div>}
      {projectError && <div className="error">{projectError}，请重选工作区或刷新。</div>}
      <div className="composer">
        <textarea ref={area} value={draft} disabled={pendingStart} maxLength={60000} onChange={event => change(event.target.value)} placeholder={path ? t('描述你想复现的论文、表格或实验…') : t('输入问题或粘贴论文内容，直接开始讨论…')} onKeyDown={event => {
          if (!event.shiftKey && confirmedEnter(event.nativeEvent)) {event.preventDefault(); submit()}
        }}/>
        <div className="compose-bottom">
          <SessionControls key={session?.base_url} session={session} project={!!path} selection={selection} choose={choose} busy={busy || !!pendingStart || (!!session && !connected)} refresh={refresh} notify={notify}/>
          {workspace && <Planning key={workspace.id} workspace={workspace} busy={busy || !!pendingStart} refresh={refresh}/>}
          {session && !connected && <small>{t('连接中…')}</small>}
          {busy ? <StopTurn active={runs.some(runningJob)} owned={owned} view={() => viewExperiments?.()}
            stop={ids => send({type:'interrupt',turnId,runs:ids})}/> :
            <button className="send" disabled={!draft.trim() || pendingStart || !!projectError || (!!session && !connected) || session?.needs_key} title={t('发送')} onClick={submit}><ArrowUp/></button>}
        </div>
      </div>
      <div className="footnote"><WorkspaceSelector path={path} workspaces={workspaces} disabled={!!pendingStart || (!!session && !path && (busy || !connected))}
        select={target => switchTo?.(target,excerpt())} add={() => create(excerpt())} manage={() => manage?.()}/>
        <span>{!path && '仅讨论 · 工具已关闭 · '}{t('Enter 发送 · Shift + Enter 换行')}</span><small>{workspace?.environment==='ssh' ? 'SSH' : workspace?.environment==='opensandbox' ? 'OpenSandbox · 99' : t('本地执行')}</small></div>
    </div>
  </main>
}
