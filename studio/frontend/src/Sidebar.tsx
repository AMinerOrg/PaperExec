import { useState } from 'react'
import { Archive, ArchiveRestore, ChevronDown, ChevronRight, Copy, Ellipsis, Folder, FolderOpen, Layers, LoaderCircle, MessageSquare, PencilLine, Pin, PinOff, Plus, Search, Server, Trash2, X } from 'lucide-react'
import { api, basename, Modal, pathFor, Popover, Session, Workspace, workspacePath } from './shared'
import { Environment } from './Environment'
import { LanguagePicker, t } from './i18n'

type Action = {kind:'delete'|'rename'; session:Session} | {kind:'remove'|'name'; workspace:Workspace}

export function Sidebar({sessions, workspaces, current, select, create, add, refresh, online, notify, selectedPath, managing, done}: {
  managing:boolean; done:()=>void
  sessions:Session[]; workspaces:Workspace[]; current?:Session; select:(id:string)=>void; create:(workspace?:Workspace)=>void
  add:()=>void; refresh:()=>void; online:boolean; notify:(message:string)=>void; selectedPath:string
}) {
  const [term,setTerm] = useState('')
  const [archive,setArchive] = useState(false)
  const [environment,setEnvironment] = useState(false)
  const activeWorkspace = workspaces.find(item => item.path===selectedPath)
  const [action,setAction] = useState<Action>()
  const [name,setName] = useState('')
  const [saving,setSaving] = useState(false)
  const [folded,setFolded] = useState<string[]>(() => {
    try {
      const saved = JSON.parse(localStorage.getItem('studio-folded') || '[]')
      return Array.isArray(saved) ? saved : []
    } catch {return []}
  })
  const search = term.trim().toLowerCase()
  const matches = (text:string) => text.toLowerCase().includes(search)
  const rows = managing ? [] : sessions.filter(item => !!item.archived === archive)
  const ordinary = rows.filter(item => !item.workspace && matches(item.title))
  const paths = archive ? [...new Set(rows.map(row => row.workspace).filter(Boolean))] : workspaces.map(item => item.path)
  const groups = paths.map(path => {
    const workspace = workspaces.find(item => item.path === path)
    const title = workspace?.name || basename(path)
    const all = matches(`${path} ${title}`)
    const items = rows.filter(row => row.workspace === path && (all || matches(row.title)))
    return {workspace,title,path,items,all}
  }).filter(group => group.all || group.items.length)
  function toggle(path:string) {
    const next = folded.includes(path) ? folded.filter(item => item!==path) : [...folded,path]
    setFolded(next); localStorage.setItem('studio-folded',JSON.stringify(next))
  }
  function fresh(workspace?:Workspace) {
    setArchive(false); setTerm('')
    if (workspace && folded.includes(workspace.path)) toggle(workspace.path)
    create(workspace)
  }
  async function run(operation:()=>Promise<void>) {
    if (saving) return
    setSaving(true)
    try {await operation(); setAction(undefined); refresh()}
    catch (error) {notify((error as Error).message)}
    finally {setSaving(false)}
  }
  async function edit(row:Session, changes:{title?:string; archived?:boolean; pinned?:boolean}) {
    await api(pathFor(row.id), {title:row.title,archived:!!row.archived,...changes}, 'PATCH')
    if (changes.archived && row.id===current?.id) select('')
    if (changes.archived===false) {setArchive(false); setTerm(''); select(row.id)}
  }
  async function confirm() {
    if (!action) return
    if (action.kind==='rename') await edit(action.session,{title:name.trim()})
    if (action.kind==='name') await api(workspacePath(action.workspace.id),{name:name.trim()},'PATCH')
    if (action.kind==='delete') {
      await api(pathFor(action.session.id),{},'DELETE')
      if (action.session.id===current?.id) select('')
    }
    if (action.kind==='remove') {
      await api(workspacePath(action.workspace.id),{},'DELETE')
      if (selectedPath===action.workspace.path) select('')
    }
  }
  function sessionRow(row:Session) {
    return <div key={row.id} className={'session'+(row.id===current?.id ? ' selected' : '')}>
      <button title={archive ? `恢复会话：${row.title}` : row.title} onClick={() => archive ? run(() => edit(row,{archived:false})) : select(row.id)}>
        {archive ? <ArchiveRestore/> : row.busy ? <LoaderCircle className="spin"/> : row.pinned ? <Pin/> : <MessageSquare/>}<span>{row.title}</span>
      </button>
      <Popover label={`会话操作：${row.title}`} className="icon edit" trigger={<Ellipsis/>}>{close => <>
        {archive ? <button onClick={() => {close(); run(() => edit(row,{archived:false}))}}><ArchiveRestore/>{t('恢复会话')}</button> : <>
          <button onClick={() => {close(); setName(row.title); setAction({kind:'rename',session:row})}}><PencilLine/>{t('重命名')}</button>
          <button onClick={() => {close(); run(() => edit(row,{pinned:!row.pinned}))}}>{row.pinned ? <PinOff/> : <Pin/>}{row.pinned ? t('取消置顶') : t('置顶会话')}</button>
          <button disabled={row.busy} onClick={() => {close(); run(() => edit(row,{archived:true}))}}><Archive/>{t('归档会话')}</button>
        </>}
        <hr/><button className="danger" disabled={row.busy} onClick={() => {close(); setAction({kind:'delete',session:row})}}><Trash2/>{t('删除会话')}</button>
        {row.busy && <p className="hint">{t('请先停止当前回合')}</p>}
      </>}</Popover>
    </div>
  }
  function actions(item:Workspace) {
    const busy = sessions.some(row => row.workspace===item.path && row.busy)
    return <Popover label={`工作区操作：${item.name}`} trigger={<Ellipsis/>}>{close => <>
      <button disabled={!item.available} onClick={() => {close(); fresh(item)}}><Plus/>{t('新建会话')}</button>
      {item.can_open!==false && <button disabled={!item.available} onClick={() => {close(); run(async () => {await api(workspacePath(item.id)+'/open',{})})}}><FolderOpen/>{t('在文件管理器中打开')}</button>}
      <button onClick={() => {close(); setName(item.name); setAction({kind:'name',workspace:item})}}><PencilLine/>{t('修改显示名称')}</button>
      <button onClick={() => {close(); run(async () => {await navigator.clipboard.writeText(item.path); notify(t('路径已复制'))})}}><Copy/>{t('复制路径')}</button>
      <button onClick={() => {close(); run(async () => {await api(workspacePath(item.id),{pinned:!item.pinned},'PATCH')})}}>{item.pinned ? <PinOff/> : <Pin/>}{item.pinned ? t('取消置顶') : t('置顶工作区')}</button>
      <hr/><button className="danger" disabled={busy} onClick={() => {close(); setAction({kind:'remove',workspace:item})}}><X/>{t('移除工作区')}</button>
      {busy && <p className="hint">请先停止工作区内正在执行的回合</p>}
    </>}</Popover>
  }
  const renaming = action?.kind==='name' || action?.kind==='rename'
  return <aside className="sidebar">
    <div className="brand"><span><Layers/></span>PaperExec <small>Studio</small></div>
    {managing ? <button className="primary new" onClick={done}>{t('完成工作区管理')}</button> : <button className="primary new" onClick={() => fresh()}><Plus/>{t('新建会话')}</button>}
    <div className="search"><Search/><input value={term} onChange={event => setTerm(event.target.value)} placeholder={t('搜索会话或工作区')}/></div>
    <div className="session-list">
      {archive && <div className="side-label">{t('已归档 · 点击会话恢复')}</div>}
      {!!ordinary.length && <section><div className="side-label">{t('普通会话')}</div>{ordinary.map(sessionRow)}</section>}
      {!archive && <div className="side-label">{t('工作空间')}<button className="icon" title={t('添加工作区')} onClick={add}><Plus/></button></div>}
      {groups.map(({path,workspace,title,items}) => {
        const collapsed = !search && folded.includes(path)
        return <section key={path}>
          <div className={'workspace'+(selectedPath===path ? ' current' : '')} title={path}>
            <button className="fold" aria-expanded={!collapsed} onClick={() => toggle(path)}>{collapsed ? <ChevronRight/> : <ChevronDown/>}{workspace?.pinned ? <Pin/> : <Folder/>}<strong>{title}</strong></button>
            {!archive && workspace && <><button className="icon" disabled={!workspace.available} title={t('在此工作区新建会话')} onClick={() => fresh(workspace)}><Plus/></button>{actions(workspace)}</>}
          </div>
          {workspace && !workspace.available && <small className="missing">{t('目录失效 · 请检查路径')}</small>}
          {!collapsed && items.map(sessionRow)}
          {managing && !collapsed && <small className="empty-project" style={{overflowWrap:'anywhere'}}>{path}</small>}
          {!managing && !archive && !collapsed && !items.length && workspace?.available && <button className="empty-project" onClick={() => fresh(workspace)}>{t('在此开始新会话')}</button>}
        </section>
      })}
      {!groups.length && (!ordinary.length || !archive) && <div className="side-empty"><FolderOpen/>{search ? t('没有匹配的工作区') : archive ? t('暂无归档会话') : t('还没有工作区')}{!archive && <button className="link" onClick={add}>{t('添加本地目录')}</button>}</div>}
    </div>
    {!managing && <button className="archive" onClick={() => {setArchive(!archive); setTerm('')}}><Archive/>{archive ? t('返回最近会话') : t('归档会话')}<ChevronRight/></button>}
    <LanguagePicker/>
    <button className="service" onClick={() => setEnvironment(true)} title={t('执行环境')}><Server/>{activeWorkspace?.environment==='ssh' ? 'SSH' : activeWorkspace?.environment==='opensandbox' ? 'OpenSandbox · 99' : t('本地执行')}<i className={online ? 'dot' : 'dot off'}/>{online ? t('工作台在线') : t('连接中')}<ChevronRight/></button>
    {environment && <Environment key={selectedPath} workspace={activeWorkspace} close={() => setEnvironment(false)} refresh={refresh}/>}
    {action && <Modal title={{name:t('修改显示名称'),rename:t('重命名会话'),delete:t('删除会话'),remove:t('移除工作区')}[action.kind]} close={() => setAction(undefined)}>
      {renaming && <input autoFocus aria-label={t('名称')} value={name} maxLength={100} onChange={event => setName(event.target.value)}/>}
      {action.kind==='name' && <p className="hint">仅改变 Studio 显示名称，不重命名磁盘目录。</p>}
      {action.kind==='delete' && <p>永久删除「{action.session.title}」在 Studio 中的会话和消息？此操作无法恢复。Claude Code 自身的历史不会删除。</p>}
      {action.kind==='remove' && <><strong>{action.workspace.name}</strong><p className="workspace-info">{action.workspace.path}</p><p>移除后将归档该工作区的 {sessions.filter(row => row.workspace===action.workspace.path && !row.archived).length} 个未归档会话。可重新添加目录或从归档恢复。</p></>}
      {!renaming && <p className="notice">不会删除项目文件、实验结果或 .reprostate 记录，也不会停止后台实验。</p>}
      <footer><button className="outline" onClick={() => setAction(undefined)}>{t('取消')}</button><button className={renaming ? 'primary' : 'primary destructive'} disabled={saving || (renaming && !name.trim())} onClick={() => run(confirm)}>{renaming ? t('保存') : action.kind==='delete' ? t('确认删除') : t('确认移除')}</button></footer>
    </Modal>}
  </aside>
}
