import { useEffect, useState } from 'react'
import { t } from './i18n'
import { ChevronDown, FlaskConical, Square } from 'lucide-react'
import { api, Popover, Run } from './shared'

export function runningJob(run:Run) {
  return run.background && run.returncode == null && run.status==='running'
}

export function RunAction({run,base,refresh,compact=false}:{run:Run; base:string; refresh:()=>void; compact?:boolean}) {
  const [pending,setPending] = useState(false)
  const [error,setError] = useState('')
  const cancel = runningJob(run)
  if (!base.startsWith('/api/sessions/') || !run.background || run.returncode!=null || (!cancel && run.status!=='pending')) return null
  async function act() {
    if (cancel && !confirm(`确认终止后台实验 ${run.run_id}？${run.purpose ? '\n'+run.purpose : ''}\n此操作不会中断会话。`)) return
    setPending(true); setError('')
    try {
      const result = await api<{cancelled:boolean}>(`${base}/runs/${run.run_id}/${cancel ? 'cancel' : 'attach'}`,{})
      if (cancel && !result.cancelled) setError('未确认终止，请检查实验记录。')
    } catch (error) {setError((error as Error).message)}
    finally {setPending(false); refresh()}
  }
  return <>
    <button className={cancel ? 'stop-run' : 'outline'} disabled={pending} onClick={act}>
      {cancel && <Square/>}{pending ? t('处理中…') : cancel ? compact ? t('终止') : t('终止后台实验') : t('归档已退出的实验')}
    </button>
    {error && <small className="error">{error}</small>}
  </>
}

export function Elapsed({runs}:{runs:Run[]}) {
  const [now,setNow] = useState(Date.now)
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()),1000)
    return () => window.clearInterval(timer)
  },[])
  const start = Math.min(...runs.map(run => Date.parse(run.started_at || '')).filter(Number.isFinite))
  if (!Number.isFinite(start) || now<start) return null
  const seconds = Math.floor((now-start)/1000)
  return <small>{runs.length>1 ? t('最长') : t('已运行')} {Math.floor(seconds/60)}:{String(seconds%60).padStart(2,'0')}</small>
}

export function RunBar({runs,base,view,refresh}:{runs:Run[]; base:string; view:()=>void; refresh:()=>void}) {
  const active = runs.filter(runningJob)
  const supporting = active.filter(run => ['setup','probe','unclassified'].includes(run.activity || run.scope || '')).length
  const pending = runs.filter(run => run.background && run.status==='pending')
  const unknown = runs.filter(run => run.background && run.status==='unknown')
  if (!active.length && !pending.length && !unknown.length) return null
  return <div className="run-bar">
    <FlaskConical/>{t('工作区 ·')} {active.length>0 && <>
      {active.length>supporting && <strong>{active.length-supporting} {t('个实验运行中')}</strong>}
      {!!supporting && <strong>{supporting} {t('项辅助任务运行中')}</strong>}
      {active.length===1 && <small>{active[0].run_id}</small>}<Elapsed runs={active}/></>}
    {!!pending.length && <small>{pending.length} {t('个待归档')}</small>}
    {!!unknown.length && <small>{unknown.length} {t('个状态未知')}</small>}
    <button className="link" onClick={view}>{t('查看实验')}</button>
    {active.length===1 && <RunAction key={active[0].run_id} compact base={base} run={active[0]} refresh={refresh}/>}
  </div>
}

export function StopTurn({active,owned,stop,view}:{active:boolean; owned:Run[]; stop:(ids?:string[])=>void; view:()=>void}) {
  function combined() {
    const list = owned.map(run => `${run.run_id}  ${run.purpose || ''}`).join('\n')
    if (confirm(`停止本轮对话，并终止以下 ${owned.length} 个实验？\n${list}\n其他回合和外部实验不会停止。`)) stop(owned.map(run => run.run_id))
  }
  return <div className="turn-stop">
    <button className="send" title={t('中断本轮对话，不停止后台实验')} onClick={() => stop()}><Square fill="currentColor"/></button>
    {active && <Popover label={t('更多停止选项')} wide className="stop-menu" trigger={<ChevronDown/>}>{dismiss => <>
      <button onClick={() => {dismiss();stop()}}>{t('只停止本轮对话')}</button>
      <button disabled={!owned.length} onClick={() => {dismiss();combined()}}><span>{t('停止对话及本轮启动的实验')}
        <small>{owned.length ? `需确认：${owned.map(run => run.run_id).join('、')}` : '无已确认归属本轮的运行中实验'}</small></span></button>
      <hr/><button onClick={() => {dismiss();view()}}>{t('管理工作区实验')}</button>
    </>}</Popover>}
  </div>
}
