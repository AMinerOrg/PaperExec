import type { ReactNode } from 'react'
import { Check, ChevronRight, CircleAlert } from 'lucide-react'
import { Evidence, Stage } from './shared'
import { t } from './i18n'

export function tone(status: string) {
  if (['已完成','自检通过','文件自检通过','已生成','验证通过','减量验证通过','调整方案验证通过','替代方案验证通过','减量实验已完成','替代实验已完成','调整实验已完成'].includes(status)) return 'good'
  if (['未通过','已阻塞','参数待核对','执行失败','存在偏差','准备失败','需检查环境'].includes(status)) return 'bad'
  return ['未开始','待核查','未生成'].includes(status) ? 'badge' : 'badge attention'
}

interface Props {
  workflow: NonNullable<Evidence['workflow']>
  navigate: (tab: number, focus?:string) => void; open: (name: string) => void
  verification:ReactNode; materials:boolean; report?:string
}

export function Workflow({workflow,navigate,open,verification,materials,report}: Props) {
  function follow(stage:Stage) {
    if (stage.key==='experiment') return navigate(2)
    if (stage.key==='package') return report ? open(report) : navigate(3)
    if (stage.key==='map' && materials) return navigate(0,'materials')
    const archive = stage.currentArchive || (!stage.digest && stage.archives.length===1 && stage.archives[0])
    if (archive) return open(archive)
    if (stage.archives.length) return navigate(3)
    navigate(0,stage.key==='map' && document.getElementById('settings') ? 'settings' : 'goals')
  }
  return <section className="stages">
    <h3>{t('复现流程')}</h3>
    {workflow.stages.map(stage => {
      const status = stage.displayStatus || stage.status
      const state = tone(status)
      const label = <>
        <span className={`stage-index ${state}`}>{state==='good' ? <Check/> : state==='bad' ? <CircleAlert/> : null}</span>
        <strong>{t(stage.title)}</strong><span className={state}>{t(status)}</span><ChevronRight/>
      </>
      return stage.key==='verify' ? <details className="stage" key={stage.key}>
        <summary className="stage-row">{label}</summary>
        <div className="stage-body" id="verification" tabIndex={-1}>{verification}</div>
      </details> : <div className="stage" key={stage.key}>
        <button className="stage-row" onClick={() => follow(stage)}>{label}</button>
      </div>
    })}
  </section>
}
