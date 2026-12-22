import { useEffect, useState } from 'react'
import { t } from './i18n'
import { Brain, Check, ChevronDown, Cpu, ShieldCheck } from 'lucide-react'
import { api, Modal, pathFor, Session, useRead } from './shared'

interface Model {value: string; name: string; id: string; levels: string[]}
interface Catalog {models: Model[]; current: string; effort: string; permissions?:string[]; unavailable?:Record<string,string>}
export type Selection = Pick<Session, 'model' | 'effort'> & {permission?: string}
const permissions: Record<string,string> = {default:'默认审批', plan:'规划模式', acceptEdits:'自动接受编辑', auto:'Auto', dontAsk:'仅预授权', bypassPermissions:'跳过审批'}
const descriptions:Record<string,string> = {
  default:'按 Claude Code 规则审批', plan:'先分析和制定计划', acceptEdits:'自动接受常规文件编辑',
  auto:'由 Claude 智能审批，并非全部允许', dontAsk:'未预授权的操作直接拒绝', bypassPermissions:'本地工作区不开放，需隔离环境',
}
const efforts: Record<string,string> = {low: '低', medium: '中', high: '高', xhigh: '极高', max: '最大'}

export function HostSettings({session, close, refresh}: {session?: Session; close: () => void; refresh: () => void}) {
  const [custom, setCustom] = useState(!!session?.base_url)
  const [url, setUrl] = useState(session?.base_url || '')
  const [key, setKey] = useState('')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const address = custom ? url.trim().replace(/\/+$/, '') : ''
  const changing = address !== (session?.base_url || '')
  async function save() {
    if (!session || saving) return
    setSaving(true); setError('')
    try {
      await api(pathFor(session.id) + '/connection', {base_url:address, api_key:custom ? key.trim() : ''}, 'PUT')
      setKey(''); refresh(); close()
    } catch (error) {setError((error as Error).message); setSaving(false)}
  }
  return <Modal title={t('宿主与模型服务')} close={close}>
    <div className="choices">
      <button className="chosen"><Check/>Claude Code</button>
      <button disabled>Codex<small>{t('待接入')}</small></button>
      <button disabled>ZCode<small>{t('待接入')}</small></button>
    </div>
    <p className="hint">Studio 使用 SDK 自带的 Claude Code。绑定工作区后加载 PaperExec 插件。模型和推理强度在输入框下方调整。</p>
    {!session ? <p className="workspace-info">{t('当前跟随本机配置。发送首条消息后，可修改会话连接。')}</p> : <>
      <label className="field">{t('当前会话的连接方式')}
        <select value={custom ? 'custom' : 'local'} disabled={session.busy || saving} onChange={event => {setCustom(event.target.value === 'custom'); setKey(''); setError('')}}>
          <option value="local">{t('使用本机 Claude Code 配置')}</option><option value="custom">{t('自定义 Anthropic 兼容服务')}</option>
        </select>
      </label>
      {custom ? <>
        <label className="field">Base URL<input type="url" value={url} disabled={saving || session.busy} autoComplete="off" placeholder="https://api.example.com" onChange={event => {setUrl(event.target.value); setKey('')}}/></label>
        <label className="field">API Key<input type="password" value={key} disabled={saving || session.busy} autoComplete="new-password" placeholder={session.base_url && !session.needs_key ? '已设置，填写新 Key 可替换' : '请输入该服务专用的 API Key'} onChange={event => setKey(event.target.value)}/></label>
        <p className="hint">{t('仅使用可信服务，消息和相关文件内容可能发送至该地址。Studio 只在服务内存中保留 Key，重启或归档后需重填。自定义连接不读取本机用户设置文件。')}</p>
      </> : <p className="hint">{t('沿用启动 Studio 时的环境和 Claude 用户级配置。不改写全局设置，不额外启用工作区中的项目级配置。')}</p>}
      {changing && <div className="notice">改变连接地址后将从新的 Claude 上下文开始。旧消息仍可查看，已登记的实验和文件不会删除。</div>}
      {session.busy && <p className="hint">请在本轮结束后修改设置。</p>}
      {error && <div className="error">{error}</div>}
      <footer><button className="outline" onClick={close}>{t('关闭')}</button><button className="primary" disabled={session.busy || saving || (custom ? !address || !key.trim() : !changing)} onClick={save}>{custom ? t('应用到当前会话') : t('恢复本机配置')}</button></footer>
    </>}
  </Modal>
}

export function SessionControls({session, selection, choose, busy, refresh, notify, project}: {
  session?: Session; selection?: Selection; choose?: (selection: Selection) => void
  busy: boolean; refresh: () => void; notify: (error: string) => void; project?: boolean
}) {
  const [editing, setEditing] = useState(false)
  const [custom, setCustom] = useState('')
  const [saving, setSaving] = useState(false)
  const disabled = busy || saving
  const {model, effort} = session || selection || {model:'', effort:''}
  const permission = session?.permission || selection?.permission || 'default'
  const [retry, setRetry] = useState(0)
  const query = new URLSearchParams({model, ident:session?.base_url ? session.id : ''})
  const {data, error} = useRead<Catalog>(session?.needs_key ? '' : `/api/models?${query}`, 0, retry)
  useEffect(() => {
    const loaded = Date.now()
    function reload() {
      if (Date.now() - loaded > 60000) setRetry(value => value + 1)
    }
    window.addEventListener('focus',reload)
    return () => window.removeEventListener('focus',reload)
  }, [data, retry])
  const models = data?.models || []
  const available = data?.permissions || ['default','plan','acceptEdits']
  const effective = session?.effective_permission
  const showMode = effective || permission
  const modeTitle = `${t('请求：')}${t(permissions[permission])} · ${effective ? t('宿主最近确认：')+t(permissions[effective] || effective) : t('等待宿主确认')} · ${t(descriptions[permission])}`
  function modeOption(value:string) {
    const supported = value!=='bypassPermissions' && available.includes(value)
    return <option value={value} key={value} disabled={!supported}>{t(permissions[value])} · {supported || value==='bypassPermissions' ? t(descriptions[value]) : data?.unavailable?.[value] || t('宿主支持情况未确认')}</option>
  }
  const selected = models.find(item => item.value === model) || models.find(item => item.id === (data?.current || model))
  const current = data?.current || selected?.id || model || (data ? t('自动') : error || session?.needs_key ? t('跟随宿主') : t('读取中…'))
  const levels = selected?.levels ?? (session?.base_url ? Object.keys(efforts) : [])
  const unsupported = !!selected && !levels.length
  const active = effort || data?.effort || ''
  const strength = unsupported ? t('不支持') : efforts[active] || (data || error || session?.needs_key ? t('自动') : t('读取中…'))
  async function apply(changes: Partial<Pick<Session, 'model' | 'permission' | 'effort'>>) {
    if (!session) {
      choose?.({...selection,model,effort,...changes})
      return
    }
    setSaving(true)
    try {
      await api(pathFor(session.id) + '/settings', {model, permission, effort, ...changes}, 'PUT')
      setEditing(false); refresh()
    } catch (error) {notify((error as Error).message)}
    finally {setSaving(false)}
  }
  return <>
    {(session?.workspace || project) && <label className="setting" title={modeTitle}><ShieldCheck/><span>{t(permissions[showMode] || showMode)}{effective && effective!==permission ? ' · '+t('实际') : !effective && permission==='auto' ? ' · '+t('待确认') : ''}</span>
      <select aria-label={t('权限模式')} value={permission} disabled={disabled} onChange={event => apply({permission:event.target.value})}>
        <optgroup label="Claude Code">{['default','plan','acceptEdits','auto'].map(modeOption)}</optgroup>
        <optgroup label={t('高级模式')}>{['dontAsk','bypassPermissions'].map(modeOption)}</optgroup>
      </select><ChevronDown/>
    </label>}
    <label className="setting model" title={`${model ? t('当前会话') : t('跟随 Claude Code')} · ${current}`}><Cpu/><span>{current}</span>
      <select aria-label={t('模型')} value={model} disabled={disabled || session?.needs_key || (!data && !error)} onChange={event => {
        if (event.target.value === '@custom') {setCustom(model); setEditing(true)}
        else {
          const next = models.find(item => item.value === event.target.value)
          apply({model:event.target.value, effort:next?.levels.includes(effort) ? effort : ''})
        }
      }}>
        <option value="">{t('跟随 Claude Code')}{!model && data?.current ? ` · ${current}` : ''}</option>
        {models.map(item => <option key={item.value} value={item.value}>{item.name}{item.id !== item.name ? ` · ${item.id}` : ''}</option>)}
        {model && !models.some(item => item.value === model) && <option value={model}>{model}（已保存）</option>}
        {session?.base_url && <option value="@custom">自定义服务模型 ID…</option>}
      </select><ChevronDown/>
    </label>
    <label className="setting" title={unsupported ? t('不支持') : `${effort ? t('当前会话') : t('跟随 Claude Code')} · ${active || strength}`}><Brain/><span>{t(strength)}</span>
      <select aria-label={t('推理强度')} value={effort} disabled={disabled || session?.needs_key || (!data && !error) || (!levels.length && !effort)} onChange={event => apply({effort:event.target.value})}>
        <option value="">{t('跟随 Claude Code')}{data?.effort && levels.length ? ` · ${t(efforts[data.effort])}` : ''}</option>
        {levels.map(value => <option value={value} key={value}>{t(efforts[value])} · {value}</option>)}
        {effort && !levels.includes(effort) && <option value={effort}>{efforts[effort]}（请恢复自动）</option>}
      </select><ChevronDown/>
    </label>
    {error && <button className="link" title={error} onClick={() => setRetry(value => value+1)}>{t('重试读取模型')}</button>}
    {editing && <Modal title={t('自定义模型 ID')} close={() => setEditing(false)}>
      <input autoFocus aria-label={t('自定义模型 ID')} maxLength={100} value={custom} onChange={event => setCustom(event.target.value)} placeholder="填写当前模型服务支持的模型 ID"/>
      <p className="hint">仅更改当前会话下一轮使用的模型，不更改连接地址。</p>
      <footer><button className="primary" disabled={disabled || !/^[a-zA-Z0-9._:/-]+(\[1m\])?$/.test(custom.trim())} onClick={() => apply({model:custom.trim(),effort:''})}>{t('应用')}</button></footer>
    </Modal>}
  </>
}
