import { useEffect, useRef, useState } from 'react'
import { t } from './i18n'
import { ArrowUp, CircleAlert, CircleCheck, Cloud, Folder, FolderOpen, LoaderCircle, Server } from 'lucide-react'
import { api, ApiError, capacity, Modal, Workspace, workspacePath } from './shared'

type Device = {name:string; free?:number; total?:number}
type Resources = {
  cpu?:number; memory_available?:number|null; memory_limit?:number|null; memory_estimated?:boolean; disk_free?:number
  chip?:string; architecture?:string; unified_memory?:boolean; rosetta?:boolean
  gpu?:string; gpu_devices?:Device[]; gpu_status?:string; acceleration?:string; accelerated_devices?:string[]
  python?:string; platform?:string; bootstrap?:string; science_packages?:string[]
}
const gibibytes = (bytes:number) => `${(bytes/2**30).toFixed(1)} GiB`
const defaultRoot = '~/paperexec/tasks'
type ServerChoice = {selection:string; alias:string; host:string; user:string; port:number; python:string; edit?:boolean; auth?:'key'|'password'; work_root?:string; default_root?:string}
type SSHCheck = {target:string;ticket:string;valid_until:number;resources:Resources & {python_path?:string;work_root?:string;root_exists?:boolean}}
const blankServer:ServerChoice = {selection:'',alias:'',host:'',user:'',port:22,python:'python3'}
type Snapshot = Resources & {checked_at:number; valid_until:number; source:'acceptance'|'idle'}
type Sandbox = {sdk:boolean; configured:boolean; healthy:boolean; domain:string; idle?:boolean; snapshot?:Snapshot}
type Action = 'test'|'apply'|'key'|'release'|'browse'
type Directory = {path:string;parent:string;children:string[];disk_free:number;truncated?:boolean}
const stages:Record<string,string> = {
  health:'连接远程服务',create:'创建临时沙盒',resources:'检测计算资源',upload:'上传测试脚本',
  execute:'运行测试程序',download:'校验回传结果',release:'释放沙盒',save:'保存凭据',
}

function Graphics({value}:{value:Resources}) {
  const devices = value.gpu_devices || []
  const counts = new Map<string,number>()
  for (const device of devices) counts.set(device.name,(counts.get(device.name) || 0)+1)
  const names = Array.from(counts,([name,count]) => count>1 ? `${name} × ${count}` : name)
  const memory = !value.unified_memory && devices.length>0 && devices.every(device => device.total!=null && device.free!=null)
  const states:Record<string,string> = {not_seen:'未检测到可见设备',error:'检测失败'}
  const backends:Record<string,string> = {cpu:'仅 CPU',missing:'未安装 PyTorch',error:'检测失败',unavailable:'加速不可用',cuda:'CUDA',rocm:'ROCm',mps:'MPS'}
  const count = value.accelerated_devices?.length
  return <>
    <span className="gpu-row">GPU <strong>{names.join(' · ') || value.gpu || t(states[value.gpu_status || ''] || '待检测')}</strong></span>
    {memory && <span className="gpu-row">{t('可用显存')} <strong>{gibibytes(devices.reduce((sum,item) => sum+item.free!,0))} / {gibibytes(devices.reduce((sum,item) => sum+item.total!,0))}</strong></span>}
    {value.acceleration && <span className="gpu-row">PyTorch <strong>{t(backends[value.acceleration] || '待检测')}{count ? ` × ${count}` : ''}</strong></span>}
    {devices.length>1 && <details><summary>{t('GPU 详情')}</summary>{devices.map((device,index) => <span key={index}>GPU {index} · {device.name} {!value.unified_memory && device.total!=null && <strong>{device.free!=null ? gibibytes(device.free) : t('未知')} / {gibibytes(device.total)}</strong>}</span>)}</details>}
  </>
}

function ResourceCard({value}:{value?:Resources}) {
  if (!value) return <div className="resources" aria-label={t('沙盒申请规格')}>
    <span>{t('申请 CPU')} <strong>2 vCPU</strong></span><span>GPU <strong>{t('待检测')}</strong></span>
    <span>{t('申请内存')} <strong>4 GiB</strong></span><span>{t('可用磁盘')} <strong>{t('待检测')}</strong></span>
    <small>尚无实测数据，首次测试后显示可用内存和磁盘。</small>
  </div>
  const mac = value.platform==='Darwin'
  return <div className="resources">
    {value.bootstrap && <span className="gpu-row">{t('科研环境')} <strong>{value.bootstrap==='unavailable' ? t('可检查已有依赖 · 暂不能新建隔离环境') : value.science_packages?.length ? `${t('可复用缓存')} · ${value.science_packages.join(', ')}` : t('首次实验按需准备')}</strong></span>}
    {mac && value.chip && <span className="gpu-row">{t('处理器')} <strong>{value.chip}</strong></span>}
    <span>CPU <strong>{value.cpu ?? t('未知')}</strong></span>
    {mac && <span>{t(value.unified_memory ? '统一内存' : '物理内存')} <strong>{value.memory_limit!=null ? gibibytes(value.memory_limit) : t('未知')}</strong></span>}
    <span>{t(value.memory_estimated ? '可用内存（估算）' : '可用内存')} <strong>{mac && value.memory_available!=null ? gibibytes(value.memory_available) : capacity(value.memory_available)}</strong></span>
    <span className="gpu-row">{t('可用磁盘')} <strong>{capacity(value.disk_free)}</strong></span>
    <Graphics value={value}/>
    <small>{[mac ? 'macOS' : value.platform,value.python && `Python ${value.python}`,value.architecture,value.rosetta && 'Rosetta'].filter(Boolean).join(' · ')}</small>
    {value.unified_memory && <small>{t('CPU 和 GPU 共享统一内存，不额外计算显存。')}</small>}
    {value.acceleration==='mps' && <small>{t('当前 Python 可用 MPS，不代表实验代码支持 MPS 或 CUDA。')}</small>}
    {value.rosetta && <small>{t('Python 正通过 Rosetta 运行，建议使用原生 arm64 环境。')}</small>}
  </div>
}

function RemoteFolders({folder,busy,error,load,choose,close}:{folder:Directory;busy:boolean;error?:ApiError;load:(path:string,create?:string)=>void;choose:()=>void;close:()=>void}) {
  const [address,setAddress] = useState(folder.path)
  const [newName,setNewName] = useState<string>()
  return <Modal title={t('选择远程工作目录')} close={() => {if (!busy) close()}}>
    <fieldset className="ssh-fields" disabled={busy}>
      <div className="row"><input aria-label={t('目录路径')} value={address} onChange={event => setAddress(event.target.value)} onKeyDown={event => {if (event.key==='Enter') load(address)}}/>
        <button className="outline" disabled={!address.trim()} onClick={() => load(address)}>{t('前往')}</button></div>
      <div className="picker"><div className="row">
        <button disabled={folder.parent===folder.path} onClick={() => load(folder.parent)}><ArrowUp/>{t('上一级')}</button>
        <button onClick={() => load('~')}>{t('用户主目录')}</button>
        <button onClick={() => setNewName('')}>{t('新建文件夹')}</button>
      </div><div className="folders">{folder.children.map(name => <button key={name} onClick={() => load(folder.path.replace(/\/$/,'')+'/'+name)}><Folder/>{name}</button>)}
        {!folder.children.length && <small>{t('没有子目录，可直接选择当前目录')}</small>}
        {folder.truncated && <small>{t('仅显示前 300 个目录，可直接输入路径。')}</small>}
      </div></div>
      {newName!==undefined && <div className="row"><input autoFocus aria-label={t('文件夹名称')} placeholder={t('文件夹名称')} value={newName} onChange={event => setNewName(event.target.value)}/>
        <button className="outline" disabled={!newName.trim()} onClick={() => load(folder.path,newName)}>{t('创建并进入')}</button></div>}
      <small>{t('可用磁盘')} · {capacity(folder.disk_free)}</small>
    </fieldset>
    {error && <Failure error={error}/>}
    <footer><button disabled={busy} onClick={close}>{t('取消')}</button><button className="primary" disabled={busy || address!==folder.path} onClick={choose}>{busy ? <LoaderCircle className="spin"/> : t('选择此目录')}</button></footer>
  </Modal>
}

function Failure({error}:{error:ApiError}) {
  return <div role="alert" className="error">
    {error.stage && <strong>{t(stages[error.stage])} {t('失败：')} </strong>}{error.message}
    {error.code && <details><summary>{t('错误详情')}</summary>{error.code}{error.httpStatus && ` · HTTP ${error.httpStatus}`}</details>}
  </div>
}

function Progress({path}:{path:string}) {
  const [stage,setStage] = useState('health')
  useEffect(() => {
    let active = true
    let timer:number
    async function poll() {
      const state = await api<{stage?:string}>(path+'/progress',{}).catch(() => null)
      if (!active) return
      if (state?.stage) setStage(state.stage)
      timer = window.setTimeout(poll,600)
    }
    timer = window.setTimeout(poll,350)
    return () => {active=false;clearTimeout(timer)}
  },[path])
  return <div className="row sandbox-state" role="status"><LoaderCircle className="spin"/>{t(stages[stage])}…</div>
}

export function Environment({workspace,close,refresh}:{workspace?:Workspace; close:()=>void; refresh:()=>void}) {
  const [mode,setMode] = useState(workspace?.environment || 'local')
  const [local,setLocal] = useState<Resources>()
  const [status,setStatus] = useState<Sandbox>()
  const [error,setError] = useState<ApiError>()
  const [action,setAction] = useState<Action>()
  const [editing,setEditing] = useState(false)
  const [key,setKey] = useState('')
  const [release,setRelease] = useState(false)
  const [notice,setNotice] = useState('')
  const [revision,setRevision] = useState(0)
  const [now,setNow] = useState(Date.now)
  const path = workspacePath(workspace?.id || '')
  const base = path+'/sandbox'
  const remote = mode==='opensandbox'
  const ssh = mode==='ssh'
  const [choices,setChoices] = useState<ServerChoice[]>([])
  const [server,setServer] = useState<ServerChoice>(blankServer)
  const [checked,setChecked] = useState<SSHCheck>()
  const [folder,setFolder] = useState<Directory>()
  const [makeDefault,setMakeDefault] = useState(true)
  const passwordInput = useRef<HTMLInputElement>(null)
  const [connected,setConnected] = useState<{resources:Resources;checked_at:number}>()
  const [reauth,setReauth] = useState(false)
  const password = server.auth==='password'
  const workRoot = server.work_root ?? defaultRoot
  const savedRoot = !server.edit && server.default_root
  const canTest = !!workRoot.trim() && !!server.alias.trim() && !!server.host.trim() && !!server.python.trim() && server.port>=1 && server.port<=65535 && (!password || !!server.user.trim())
  const fresh = checked && now<checked.valid_until*1000
  const currentLogin = ssh && password && connected && !reauth && !checked
  const pending = useRef<string>('')
  function discard() {
    if (pending.current) void api('/api/ssh/discard',{ticket:pending.current}).catch(() => {})
    pending.current=''
  }
  useEffect(() => discard,[ssh])
  function changeServer(fields:Partial<ServerChoice>) {
    if (fields.work_root===undefined || fields.selection!==undefined) discard()
    if (fields.selection!==undefined) setMakeDefault(!fields.selection)
    setReauth(false);setConnected(undefined)
    if (passwordInput.current && fields.work_root===undefined) passwordInput.current.value=''
    setChecked(undefined);setError(undefined);setNotice('');setServer(current => fields.selection!==undefined ? fields as ServerChoice : {...current,...fields})
  }
  const snapshot = status?.snapshot
  const stale = !!snapshot && now >= snapshot.valid_until*1000
  const verified = !!status?.healthy && status.sdk && status.configured && snapshot?.source==='acceptance' && !stale
  const busy = !!action
  const testing = action==='test' || action==='key' || (remote && action==='apply' && !verified)
  const available = !!status?.healthy && status.sdk && status.configured

  useEffect(() => {
    let active = true
    setConnected(undefined)
    if (!ssh || !password || !server.selection || server.selection!==workspace?.ssh_target || server.edit || !choices.includes(server)) return
    const check = () => api<{connected:boolean;target:string;resources:Resources;checked_at:number}>(path+'/ssh/status').then(value => {
      if (active) setConnected(value.connected && value.target===server.selection ? value : undefined)
    }).catch(() => {if (active) setConnected(undefined)})
    void check()
    const timer = setInterval(check,10000)
    return () => {active=false;clearInterval(timer)}
  },[ssh,password,server,path,workspace?.ssh_target,choices])

  useEffect(() => {
    if (!workspace) return
    let active = true
    setError(undefined); setNotice(''); setRelease(false)
    if (ssh) {
      api<ServerChoice[]>(path+'/ssh/servers').then(list => {
        if (!active) return
        setChoices(list)
        const current = list.find(item => item.selection===workspace?.ssh_target)
        changeServer(current || blankServer)
      }).catch(reason => {if (active) setError(reason)})
    } else if (remote) {
      setStatus(undefined)
      api<Sandbox>(base+'/health',{}).then(result => {
        if (active) {setStatus(result);setNow(Date.now())}
      }).catch(reason => {if (active) setError(reason)})
    } else {
      api<Resources>(base+'/local',{}).then(result => {if (active) setLocal(result)}).catch(reason => {if (active) setError(reason)})
    }
    return () => {active=false}
  },[base,remote,ssh,revision])

  useEffect(() => {
    if (!snapshot && !checked) return
    const timer = setInterval(() => setNow(Date.now()),10000)
    return () => clearInterval(timer)
  },[snapshot,checked])

  function edit(open:boolean) {
    setEditing(open); setKey(''); setError(undefined); setNotice('')
  }

  async function authenticate(browseOnly=false) {
    const input = passwordInput.current
    const reuse = password && !browseOnly ? pending.current : ''
    if (password && !reuse && !input?.value) throw new ApiError(t('请输入 SSH 密码'))
    if (!reuse) discard()
    const request = api<SSHCheck>('/api/ssh/test',{...server,
      ...(browseOnly ? {work_root:'~',browse_only:true} : {}),
      ...(reuse ? {reuse_ticket:reuse} : password ? {password:input!.value} : {})})
    if (input) input.value=''
    const result = await request
    pending.current=result.ticket
    return result
  }

  async function browse(directory:string,create='') {
    setAction('browse');setError(undefined)
    try {
      if (!currentLogin && !pending.current) await authenticate(true)
      const source = currentLogin ? {workspace:workspace?.id,target:server.selection} : {ticket:pending.current}
      setFolder(await api<Directory>('/api/ssh/folders',{...source,path:directory || '~',create,nearest:!folder}))
    } catch (reason) {setError(reason as ApiError)} finally {setAction(undefined)}
  }

  async function perform(next:Action) {
    setAction(next); setError(undefined); setNotice('')
    try {
      if (ssh) {
        let value = checked
        if (next==='test' || !value || Date.now()>=value.valid_until*1000) {
          setChecked(undefined)
          value = await authenticate()
          setChecked(value);setNow(Date.now());setNotice(t('SSH 连接成功'))
        }
        if (next==='apply') {
          await api(path,{environment:mode,ssh_target:value.target,ssh_ticket:value.ticket,ssh_default:makeDefault || undefined},'PATCH')
          pending.current=''
          refresh();close()
        }
        return
      }
      if (next==='release') {
        await api(base+'/release',{})
        setRelease(false);setRevision(value => value+1)
        return
      }
      if (next==='key' || next==='test' || (next==='apply' && remote && !verified)) {
        setKey('')
        const result = next==='key'
          ? await api<Snapshot>('/api/sandbox/key',{key:key.trim(),replace:!!status?.configured})
          : await api<Snapshot>(base+'/acceptance',{})
        setStatus(previous => previous && {...previous,configured:true,healthy:true,snapshot:result})
        setNow(Date.now()); setEditing(false)
        setNotice(next==='key' ? t('凭据已验证并保存。') : t('测试通过，临时实例已释放。'))
      }
      if (next==='apply') {
        await api(path,{environment:mode},'PATCH'); refresh(); close()
      }
    } catch (reason) {
      const failure = reason as ApiError
      if (ssh) {discard();setChecked(undefined);setNotice('')}
      if (remote && next!=='key' && next!=='release') {
        setStatus(previous => previous && {...previous,snapshot:undefined,healthy:failure.code!=='network'})
      }
      setError(failure)
    } finally {setAction(undefined)}
  }

  if (folder) return <RemoteFolders key={folder.path} folder={folder} busy={busy} error={error} load={browse}
    close={() => {setFolder(undefined);setError(undefined)}} choose={() => {
      if (workRoot!==folder.path) changeServer({work_root:folder.path})
      setFolder(undefined);setError(undefined)
    }}/>

  if (editing) return <Modal title={t('OpenSandbox 配置')} close={() => {if (!busy) edit(false)}}>
    <p>OpenSandbox · 99</p>
    <p className="hint">http://{status?.domain} · 当前用户的所有工作区共享</p>
    <label className="field">OpenSandbox API Key<input type="password" autoComplete="new-password" disabled={busy} value={key}
      placeholder={status?.configured ? '已配置，填写新 Key 可替换' : '请输入沙盒专用凭据'} onChange={event => setKey(event.target.value)}/></label>
    <p className="notice">{t('HTTP 明文传输，凭据在本机明文保存。')}</p>
    <p className="hint">{t('验证时将创建临时实例。')}</p>
    {testing && <Progress path={base}/>}
    {error && <Failure error={error}/>}
    {error && status?.configured && error.code && error.code!=='changed' && <p className="hint">{t('原配置未变。')}</p>}
    <footer><button disabled={busy} onClick={() => edit(false)}>{t('取消')}</button>
      <button className="primary" disabled={busy || !key.trim()} onClick={() => perform('key')}>{t('验证并保存')}</button></footer>
  </Modal>

  const failed = !!error || status?.healthy===false
  const label = failed ? t('环境异常') : !status ? t('正在连接远程服务…') : !available ? t('未配置') : verified ? t('环境可用') : t('服务在线 · 待测试')
  return <Modal title={t('执行环境')} close={() => {if (!busy) close()}}>
    {!workspace ? <p>{t('请先选择工作区。普通对话不会启动实验。')}</p> : <>
      <p className="workspace-info">{workspace.path}</p>
      <div className="choices">
        <button title={t('本机直接执行，不提供沙盒隔离')} disabled={busy} className={mode==='local' ? 'chosen' : ''} onClick={() => setMode('local')}><Server/>{t('本机')}</button>
        <button disabled={busy} className={remote ? 'chosen' : ''} onClick={() => setMode('opensandbox')}><Cloud/>OpenSandbox · 99</button>
        <button disabled={busy} className={ssh ? 'chosen' : ''} onClick={() => setMode('ssh')}><Server/>SSH</button>
      </div>
      {ssh ? <fieldset disabled={busy} className="ssh-fields">
        <label className="field">{t('SSH 服务器')}<select value={server.selection} onChange={event => changeServer(choices.find(item => item.selection===event.target.value) || blankServer)}>
          <option value="">{t('新增服务器')}</option>
          {choices.map(item => <option key={item.selection} value={item.selection}>{item.alias} · {item.user && item.user+'@'}{item.host}:{item.port} · {item.selection.startsWith('config:') ? '~/.ssh/config' : item.python}{item.auth==='password' && ' · '+t('密码登录')}{item.work_root && ' · '+item.work_root}</option>)}
        </select></label>
        {server.selection && <button className="link" onClick={() => changeServer(server.edit ? choices.find(item => item.selection===server.selection)! : {edit:true})}>{t(server.edit?'取消编辑':'编辑服务器')}</button>}
        {(!server.selection || server.edit) && <div className="ssh-grid">{(['alias','host','user','port'] as const).map((key,index) => <label className="field" key={key}>{t(['别名','主机','用户名','端口'][index])}<input type={key==='port'?'number':'text'} value={server[key]} onChange={event => changeServer({[key]:key==='port'?Number(event.target.value):event.target.value})}/></label>)}</div>}
        <label className="field">{t('认证方式')}<select value={server.auth || 'key'} onChange={event => changeServer({auth:event.target.value as ServerChoice['auth']})}>
          <option value="key">{t('本机密钥 / SSH Agent')}</option><option value="password">{t('密码登录')}</option>
        </select></label>
        {password && <>
          {!server.user && server.selection && !server.edit && <small>{t('请编辑服务器并填写用户名')}</small>}
          {currentLogin && <small role="status">{t('当前工作区已连接')} · {t('最近检测')} {new Date(connected.checked_at*1000).toLocaleString()}</small>}
          {!currentLogin && !pending.current && <label className="field">{t('SSH 密码')}<input ref={passwordInput} type="password" autoComplete="off" maxLength={4096} placeholder={t('密码不保存，断开后需重新认证')}/></label>}
        </>}
        <label className="field" htmlFor="ssh-work-root">{t('远程工作目录')}</label>
        <div className="row"><input id="ssh-work-root" value={workRoot} maxLength={2048} placeholder={defaultRoot} onChange={event => changeServer({work_root:event.target.value})}/>
          <button className="outline" disabled={!server.alias || !server.host || !server.python || (password && !server.user)} onClick={() => browse(workRoot)}>{action==='browse' ? <LoaderCircle className="spin"/> : <FolderOpen/>}{t('浏览')}</button></div>
        <small>{checked?.resources.root_exists===false ? t('目录尚不存在，首次执行时创建。') : t('每个复现任务使用独立子目录。')}{checked?.resources.work_root && ` · ${checked.resources.work_root}`}</small>
        {savedRoot===workRoot ? <small>✓ {t('当前为此服务器的默认目录')}</small> : !currentLogin && <div className="row">
          <label className="row ssh-default"><input type="checkbox" checked={makeDefault} onChange={event => setMakeDefault(event.target.checked)}/>{t('设为此服务器的默认目录')}</label>
          {savedRoot && <button className="link" onClick={() => {setMakeDefault(false);changeServer({work_root:savedRoot})}}>{t('恢复默认目录')}</button>}
        </div>}
        <details key={server.selection}><summary>{t('高级设置')}</summary>
          <label className="field">{t('Python 环境')}<select value={server.python==='python3'?'auto':'custom'} onChange={event => changeServer({python:event.target.value==='auto'?'python3':''})}>
            <option value="auto">{t('自动检测')} · python3</option><option value="custom">{t('自定义路径')}</option></select></label>
          {server.python!=='python3' && <label className="field">{t('远程 Python 解释器')}<input value={server.python} placeholder="/opt/conda/envs/science/bin/python" onChange={event => changeServer({python:event.target.value})}/></label>}
          {checked?.resources.python_path && <small>{checked.resources.python_path}</small>}
        </details>
        <small>{t('仅限已信任的 Linux 主机。文件保留在服务器，非隔离沙盒。')}</small>
        {currentLogin || (password && fresh) ? <button className="link" onClick={() => {discard();setChecked(undefined);setNotice('');setReauth(true)}}>{t('重新认证')}</button>
          : <button className="outline" disabled={busy || !canTest} onClick={() => perform('test')}>{t(testing?'正在测试…':'测试连接')}</button>}
        {checked && <ResourceCard value={checked.resources}/>}
        {currentLogin && <ResourceCard value={connected.resources}/>}
      </fieldset> : !remote ? <>{local ? <ResourceCard value={local}/> : !error && <p role="status">{t('检测计算资源')}…</p>}
        {(local || error) && <button className="link" onClick={() => {setLocal(undefined);setRevision(value => value+1)}}>{t('重新检测')}</button>}</> : <>
        {testing ? <Progress path={base}/> : <div className="row sandbox-state" role="status">
          {failed ? <CircleAlert className="bad"/> : verified ? <CircleCheck className="good"/> : !status ? <LoaderCircle className="spin"/> : <Cloud/>}
          <strong>{label}</strong>
          {available ? <button className="link" disabled={busy} onClick={() => perform('test')}>{snapshot || error ? t('重新测试') : t('测试环境')}</button>
            : (status || error) && <button className="link" disabled={busy} onClick={() => setRevision(value => value+1)}>{t('重新连接')}</button>}
        </div>}
        {status && !status.healthy && !error && <p className="error" role="alert">{status.domain
          ? '无法连接沙盒服务，请检查网络和服务状态后重试。'
          : '请将 PAPEREXEC_SANDBOX_DOMAIN 设为可信的主机名:端口，然后重启 Studio。'}</p>}
        {status && !status.sdk && <p className="notice">请安装 studio/requirements-sandbox.txt 中的远程执行组件。</p>}
        <ResourceCard value={snapshot}/>
        {snapshot && <p className="hint">{snapshot.source==='idle' ? t('空闲实例上次实测') : t('最近检测')}：{new Date(snapshot.checked_at*1000).toLocaleString()}{stale && ' · 已过期，请重新测试'}</p>}
        {status && <div className="row sandbox-credentials"><span>{status.configured ? t('凭据已配置') : t('未配置沙盒凭据')}</span>
          {status.domain && <button className="outline" disabled={busy} onClick={() => edit(true)}>{status.configured ? t('修改配置') : t('配置凭据')}</button>}</div>}
        {status?.idle && (release ? <><p className="notice">释放后未回传的临时文件将丢失。</p><div className="choices"><button disabled={busy} onClick={() => setRelease(false)}>{t('取消')}</button><button disabled={busy} onClick={() => perform('release')}>{t('确认释放')}</button></div></> :
          <button className="link" disabled={busy || !available} onClick={() => setRelease(true)}>{t('释放本任务空闲沙盒')}</button>)}
        <p className="hint">{t('测试会创建临时实例，仅上传内置脚本。HTTP 未加密，请勿上传敏感材料。')}</p>
      </>}
      {error && <Failure error={error}/>}
      {notice && <p role="status" className="hint">{notice}</p>}
      <footer><small>{t('下条消息起生效，不迁移运行中的实验。')}</small>
        {currentLogin ? <button className="primary" onClick={close}>{t('完成')}</button> :
          <button className="primary" disabled={busy || (ssh && !canTest) || (remote && !available)} onClick={() => perform('apply')}>{(remote && available && !verified) || (ssh && !fresh) ? t('测试并应用') : t('应用执行环境')}</button>}</footer>
    </>}
  </Modal>
}
