import { useState } from 'react'
import { t } from './i18n'
import { ArrowUp, Check, ChevronDown, ChevronRight, Folder, FolderOpen, HardDrive, LoaderCircle, MessageSquare, Plus, Search, Settings2 } from 'lucide-react'
import { api, basename, confirmedEnter, Modal, pathFor, Popover, Session, Workspace } from './shared'

interface Directory {path: string; parent: string; children: string[]; drives: string[]}

export function NewSession({initial, close, created, session, recent = [], added, excerpt, addOnly}: {
  initial: string; close: () => void; created: (id: string, summary?: string) => void
  session?: Session; recent?: string[]; added: (workspace: Workspace) => void; excerpt?: string; addOnly?: boolean
}) {
  const [path, setPath] = useState(initial)
  const [summary, setSummary] = useState('')
  const [folder, setFolder] = useState<Directory>()
  const [picking, setPicking] = useState(false)
  const [error, setError] = useState('')
  const [pending, setPending] = useState(false)
  async function browse(name: string) {
    setError('')
    try {
      const data = await api<Directory>(`/api/directories?path=${encodeURIComponent(name)}`)
      setFolder(data); setPath(data.path)
    } catch (error) { setError((error as Error).message) }
  }
  async function pick() {
    setPicking(true); setError('')
    try {
      const result = await api<{path: string | null; fallback?: 'web'}>('/api/directories/pick', {path})
      if (result.fallback==='web') await browse(path)
      else if (result.path) {setPath(result.path); setFolder(undefined)}
    } catch (error) {
      setError((error as Error).message)
    } finally {setPicking(false)}
  }
  async function create() {
    setPending(true); setError('')
    try {
      if (session) {
        await api(pathFor(session.id)+'/workspace', {path}, 'PUT')
        created(session.id, summary.trim())
      } else {
        added(await api<Workspace>('/api/workspaces', {path}))
      }
    } catch (error) { setError((error as Error).message); setPending(false) }
  }
  return <Modal title={session ? t('绑定工作区') : addOnly ? t('添加工作区') : t('选择工作区')} close={close}>
    <label className="field">{t('论文工作区')}</label>
    <div className="row"><input autoFocus disabled={picking} value={path} onChange={event => {setPath(event.target.value); setFolder(undefined)}} onKeyDown={event => { if (confirmedEnter(event.nativeEvent)) browse(path) }} placeholder={t('输入论文所在目录的绝对路径')}/>
      <button className="outline" disabled={picking || pending} onClick={pick}>{picking ? <LoaderCircle className="spin"/> : <FolderOpen/>}{picking ? t('选择中…') : t('浏览')}</button></div>
    <button className="link" disabled={picking} onClick={() => folder ? setFolder(undefined) : browse(path)}>{folder ? t('收起目录列表') : t('在网页中选择目录')}</button>
    {!folder && recent.length > 0 && <div className="recent"><small>{t('最近使用')}</small>{recent.map(name => <button key={name} title={name} disabled={picking || pending} onClick={() => setPath(name)}><Folder/>{name}</button>)}</div>}
    {folder && <div className="picker">
      <div className="row"><button onClick={() => browse(folder.parent)}><ArrowUp/>{t('上一级')}</button>{folder.drives.map(drive => <button key={drive} onClick={() => browse(drive)}><HardDrive/>{drive.slice(0,2)}</button>)}</div>
      <div className="folders" key={folder.path}>{folder.children.map(child => <button key={child} onClick={() => browse(child)}><Folder/>{basename(child)}<ChevronRight/></button>)}
        {!folder.children.length && <small>{t('没有子目录，可直接选择当前目录')}</small>}</div>
    </div>}
    {session && <>
      <p className="notice">绑定后不可更换目录。历史消息仍可查看，Claude 将从新上下文开始。</p>
      <label className="field">讨论摘要（可选，仅放入下一条消息草稿）<textarea rows={3} value={summary} maxLength={5000} onChange={event => setSummary(event.target.value)} placeholder="填写希望延续的目标和约束，确认后再发送…"/></label>
      {excerpt && <button className="link" disabled={!!summary} onClick={() => setSummary(excerpt)}>引用最近两条对话（每条最多 2000 字）</button>}
    </>}
    <p className="hint">仅打开你信任的目录。发送消息后 Claude 可按本机权限读写文件及运行命令。已有复现任务会沿用原记录，不会自动重跑。</p>
    {error && <p className="error">{error}</p>}
    <footer><button className="outline" onClick={close}>{t('取消')}</button><button className="primary" onClick={create} disabled={!path.trim() || pending || picking}>{pending ? <LoaderCircle className="spin"/> : <Check/>}{addOnly ? t('添加工作区') : t('打开工作区')}</button></footer>
  </Modal>
}

export function WorkspaceSelector({workspaces, path, select, add, manage, disabled}: {
  workspaces:Workspace[]; path:string; select:(workspace?:Workspace)=>void; add:()=>void; manage:()=>void; disabled:boolean
}) {
  const [term,setTerm] = useState('')
  const current = workspaces.find(item => item.path===path)
  const filtered = workspaces.filter(item => `${item.name} ${item.path}`.toLowerCase().includes(term.trim().toLowerCase()))
  return <Popover wide className="folder-tag" label={path ? `切换工作区：${path}` : t('选择工作区')} disabled={disabled}
    trigger={<><FolderOpen/><span>{path ? current?.name || basename(path) : t('选择工作区（可选）')}</span><ChevronDown/></>}>
    {close => <>
      <div className="search"><Search/><input autoFocus placeholder={t('搜索工作区')} value={term} onChange={event => setTerm(event.target.value)}/></div>
      <button onClick={() => {close(); setTerm(''); select()}}><MessageSquare/>{t('无工作区 · 普通对话')}{!path && <Check className="tick"/>}</button>
      <hr/>
      {filtered.map(item => <button key={item.id} disabled={!item.available} title={item.path} onClick={() => {close(); setTerm(''); select(item)}}>
        <Folder/><span>{item.name}{!item.available && ' · 目录失效'}<small>{item.path}</small></span>{item.path===path && <Check className="tick"/>}
      </button>)}
      {!filtered.length && <p className="hint">{term ? t('没有匹配的工作区') : t('还没有工作区')}</p>}
      <hr/>
      <button onClick={() => {close(); setTerm(''); add()}}><Plus/>{t('添加工作区')}</button>
      <button onClick={() => {close(); setTerm(''); manage()}}><Settings2/>{t('管理工作区')}</button>
    </>}
  </Popover>
}

export function SwitchWorkspace({target, current, excerpt, close, confirm}: {
  target?:Workspace; current:Session; excerpt:string; close:()=>void; confirm:(summary:string)=>void
}) {
  const [summary,setSummary] = useState('')
  return <Modal title={t('切换工作区')} close={close}>
    <p className="workspace-info">{t('当前：')}{current.workspace}<br/>{t('目标：')}{target?.path || '无工作区 · 普通对话'}</p>
    <p className="hint">将在目标位置打开新会话草稿。原会话、未发送内容及后台实验不受影响。新会话默认使用本机配置。</p>
    <label className="field">带入新草稿的讨论摘要（可选）<textarea rows={3} maxLength={5000} value={summary} onChange={event => setSummary(event.target.value)}/></label>
    {excerpt && <button className="link" disabled={!!summary} onClick={() => setSummary(excerpt)}>引用最近两条对话（每条最多 2000 字）</button>}
    <footer><button className="outline" onClick={close}>{t('取消')}</button><button className="primary" onClick={() => confirm(summary.trim())}>{t('打开新草稿')}</button></footer>
  </Modal>
}
