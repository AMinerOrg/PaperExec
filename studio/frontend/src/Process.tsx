import { useEffect, useState } from 'react'
import { t } from './i18n'
import { Check, ChevronRight, CircleAlert, ListFilter, LoaderCircle, Terminal } from 'lucide-react'
import { basename, Popover } from './shared'

export const phases:Record<string,string> = {first_response:'等待首次响应',next_response:'等待后续响应',streaming:'响应输出',limited:'模型限流',retry:'模型重试',preflight:'环境预检',approval:'等待确认',tools:'其他工具',setup:'准备实验依赖',planning:'规划实验',materials:'复现材料',experiment:'实验调用',verification:'结果验证',recovering:'正在接续中断的会话…'}

export interface EventItem {type: string; text: string; name?: string; toolId?: string; failed?: boolean; timestamp?: number; batch?:number; additional?:number; seconds?:number; timing?:{tools:number;other:number;phases?:Record<string,number>;retries?:number}}
interface Operation {input?: EventItem; output?: EventItem; index: number}
type Segment = {index: number; message: EventItem} | {index: number; operations: Operation[]; turn: number}

export function segments(items: EventItem[]) {
  const entries: Segment[] = []
  const pending = new Map<string,Operation>()
  let turn = 0
  items.forEach((item,index) => {
    if (item.type === 'user') {pending.clear(); turn++}
    if (item.type !== 'tool' && item.type !== 'output') {
      entries.push({index,message:item})
      return
    }
    if (item.type === 'output' && item.toolId) {
      const operation = pending.get(item.toolId)
      if (operation) {
        operation.output = item
        pending.delete(item.toolId)
        return
      }
    }
    const operation = item.type === 'tool' ? {index,input:item} : {index,output:item}
    if (item.type === 'tool' && item.toolId) pending.set(item.toolId,operation)
    const last = entries.at(-1)
    if (last && 'operations' in last) last.operations.push(operation)
    else entries.push({index,operations:[operation],turn})
  })
  return {entries,turn}
}

const labels: Record<string,string> = {Read:'读取文件',Edit:'编辑文件',Write:'写入文件',Glob:'查找文件',Grep:'搜索内容',
  Bash:'运行命令',PowerShell:'运行命令',WebFetch:'读取网页',WebSearch:'搜索资料',Skill:'使用技能',Agent:'执行子任务'}
const actions: Record<string,string> = {register:'登记复现任务',resume:'接续复现任务',contract:'确认任务范围',claim:'登记复现目标',
  acquire:'查找与获取复现材料',materials:'整理与核查复现材料',
  map:'关联代码与数据',run:'执行实验',attach:'结算后台实验',diagnose:'诊断实验失败',repair:'验证修复',
  'verify-number':'核对实验指标','verify-file':'核对成果文件',wait:'等待实验结果',jobs:'查看实验进度'}

function describe(input?: EventItem) {
  if (!input) return t('工具返回')
  const name = input.name || '工具调用'
  const label = t(labels[name] || name)
  try {
    const args = JSON.parse(input.text)
    if (typeof args.command === 'string' && ['Bash','PowerShell'].includes(name)) {
      const action = args.command.match(/\bpaperexec\.py["']?\s+([\w-]+)/)?.[1]
      if (action==='environment') return t('检查执行环境')
      if (action==='plan') return t('规划实验')
      if (action==='run' && args.command.includes('--setup')) return t('准备实验依赖')
      if (action==='run' && args.command.includes('--pilot-samples')) return t('试运行')
      if (action && Object.hasOwn(actions,action)) return t(actions[action])
    }
    if (typeof args.description === 'string' && args.description.trim()) return args.description.slice(0,120)
    if (typeof args.file_path === 'string') return `${label} · ${basename(args.file_path)}`
    if (typeof args.skill === 'string') return `${label} · ${args.skill}`
  } catch {return label}
  return label
}

function duration(start?: number, end?: number) {
  if (!start || !end || end < start) return ''
  const seconds = (end-start)/1000
  return seconds < 60 ? `${Number(seconds.toFixed(2))} 秒` : `${Math.floor(seconds/60)} 分 ${Math.floor(seconds%60)} 秒`
}

export function Process({operations,live,verbose}: {operations:Operation[]; live:boolean; verbose:boolean}) {
  const [expanded,setExpanded] = useState(false)
  const running = live && operations.find(operation => !operation.output)
  const failed = operations.filter(operation => operation.output?.failed)
  const incomplete = operations.filter(operation => !operation.output).length
  const [now,setNow] = useState(Date.now)
  useEffect(() => {
    if (!running) return
    const timer = window.setInterval(() => setNow(Date.now()),1000)
    return () => clearInterval(timer)
  },[!!running])
  const end = running ? now : incomplete ? undefined : operations.reduce((last,op) => Math.max(last,op.output?.timestamp || 0),0)
  const elapsed = duration(operations[0].input?.timestamp,end)
  const activity = [...new Set(operations.map(operation => describe(operation.input)))]
  const description = running ? describe(running.input) : activity.slice(0,2).join('、') + (activity.length>2 ? ' 等' : '')
  const show = verbose || expanded
  return <section className="process">
    <button className="process-head" aria-expanded={show} onClick={() => setExpanded(!expanded)} disabled={verbose}>
      {running ? <LoaderCircle className="spin"/> : failed.length || incomplete ? <CircleAlert className="warning-mark"/> : <Check className="success-mark"/>}
      <span>{running && '正在'}{description}</span><small>{operations.length} {t('次操作')}{elapsed && ` · ${elapsed}`}</small>
      {!verbose && <ChevronRight/>}
    </button>
    {failed.length > 0 && <div className="process-failure">{failed.length} 次失败 · {describe(failed.at(-1)?.input)}：{failed.at(-1)?.output?.text.slice(0,140) || '未返回错误详情'}</div>}
    {!running && incomplete > 0 && <small>{incomplete} 次操作未收到返回</small>}
    {show && operations.map(({index,input,output}) => <details key={`${index}-${verbose}`} className="tool" open={verbose}>
      <summary><Terminal/><span>{describe(input)}</span><small>{duration(input?.timestamp,output?.timestamp)}</small>
        <small className={output?.failed ? 'bad' : 'badge'}>{output ? output.failed ? t('失败') : t('完成') : live ? t('执行中') : t('未返回')}</small><ChevronRight/></summary>
      {input && <><small>{input.name} · 参数</small><pre>{input.text}</pre></>}
      {output && <><small>{t('工具返回')}</small><pre>{output.text}</pre></>}
    </details>)}
  </section>
}

export function DisplayMode({verbose,change}: {verbose:boolean; change:(value:boolean)=>void}) {
  return <Popover label={t('会话显示')} trigger={<ListFilter/>}>{close => <>
    <small>{t('会话显示')}</small>
    {[t('精简模式'),t('详细模式')].map((label,index) => <button key={label} aria-pressed={verbose===!!index} onClick={() => {change(!!index); close()}}>{label}{verbose===!!index && <Check/>}</button>)}
  </>}</Popover>
}
