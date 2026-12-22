import { lazy, Suspense, useEffect, useState, type ReactNode } from 'react'
import { t } from './i18n'
import { createPortal } from 'react-dom'
import { X } from 'lucide-react'

export interface Session {
  id: string; title: string; workspace: string; model: string; archived: number; busy: boolean
  workspace_id?: string | null; pinned?: number
  permission: string; effective_permission?: string; effort: string; base_url: string; needs_key: boolean
}

export interface Scale {
  mode:'auto'|'original'|'exact'|'cap'|'percent'; value:number|null; minimum:number
}

export interface Workspace {
  scale?:Scale
  strategy?:'auto'|'full'|'reduced'; budget_seconds?:number; deadline?:number|null; max_download_mb?:number
  environment?: 'local'|'opensandbox'|'ssh'; ssh_target?:string
  id: string; name: string; path: string; available: boolean; can_open?: boolean; pinned: number; last_used_at: number
}

export const workspacePath = (id: string) => `/api/workspaces/${id}`
export const confirmedEnter = (event:KeyboardEvent) => event.key==='Enter' && !event.isComposing && event.keyCode!==229

export function Popover({label, trigger, children, className='icon', wide=false, disabled=false}: {
  label:string; trigger:ReactNode; children:(close:()=>void)=>ReactNode; className?:string; wide?:boolean; disabled?:boolean
}) {
  const [anchor,setAnchor] = useState<HTMLButtonElement>()
  function close() {setAnchor(undefined); anchor?.focus()}
  useEffect(() => {
    if (!anchor) return
    const dismiss = () => {setAnchor(undefined); anchor.focus()}
    const escape = (event:KeyboardEvent) => {if (event.key === 'Escape') dismiss()}
    window.addEventListener('keydown',escape)
    window.addEventListener('resize',dismiss)
    return () => {window.removeEventListener('keydown',escape); window.removeEventListener('resize',dismiss)}
  },[anchor])
  const rect = anchor?.getBoundingClientRect()
  const width = Math.min(wide ? 360 : 205, innerWidth-24)
  const above = rect && rect.top > innerHeight/2
  return <>
    <button type="button" className={className} title={label} aria-label={label} aria-expanded={!!anchor} disabled={disabled} onClick={event => setAnchor(event.currentTarget)}>{trigger}</button>
    {rect && createPortal(<div className="menu-shade" onMouseDown={event => {if (event.target===event.currentTarget) close()}}>
      <div className="popover" aria-label={label} style={{width,left:Math.max(12,Math.min(rect.left,innerWidth-width-12)),
        ...(above ? {bottom:innerHeight-rect.top+5,maxHeight:rect.top-15} : {top:rect.bottom+5,maxHeight:innerHeight-rect.bottom-15})}}>
        {children(close)}
      </div></div>,document.body)}
  </>
}

export interface ExperimentSettings {
  planned:Record<string,string>; original:Record<string,string>; metrics:string[]; reason?:string
  alignment:'unspecified'|'original'|'adjusted'|'substitute'; sample_scope:'full'|'reduced'
}

export interface Run {
  request_id?:string; exploration?:{question:string;stop_when:string}
  allocation?:{phase?:string;completed:number;projected?:number;total?:number;available_seconds?:number;reserve_seconds?:number;eta_seconds?:number;at_risk?:boolean}
  phases?:Record<string,{seconds:number;units:number;artifact?:string}>; phases_invalid?:boolean
  settings?:ExperimentSettings; reported_settings?:Record<string,string>; settings_invalid?:boolean; settings_mismatch?:string[]
  activity?:string; parent_claim?:string; parent_run?:string; pilot_samples?:number; evidence_kind?:string
  adaptive_max?:number; minimum?:number; mve_metrics?:string[]; reused_python?:string
  completion?:{status:string; processed?:number; valid?:number; failed?:number; skipped?:number; source?:string; path?:string}
  scope?:string; plan_id?:string; planned_samples?:number; original_samples?:number; work_unit?:string
  stage_result?:{planned?:number;observed?:number;artifacts:string[]}
  resumed_from?:string;checkpoint?:string
  executor?:string; remote?:{state?:string;elapsed?:number;workdir?:string;partial?:Record<string,string>; resources?:{cpu?:number; memory_available?:number}}
  result_error?:{reason:string;path:string}
  cancelled?:boolean; origin?:{source:string; workspace_id?:string; session_id?:string; turn_id?:string} | null
  run_id: string; status?: string; purpose?: string; command_display?: string; command?: string[]
  returncode?: number; duration_seconds?: number; background?: boolean; timed_out?: boolean
  claim_ids?: string[]; started_at?: string; artifacts?: (string | { path: string; exists?:boolean })[]
  error_type?: string; error_signature?: string
}

export interface Stage {
  key: 'contract' | 'map' | 'experiment' | 'verify' | 'package'
  title: string; status: string; displayStatus?:string; summary: string; lines: string[]; paths: string[]
  archives: string[]; reportPath?: string; digest?: string; currentArchive?:string
}

export interface ExperimentPlan {
  population?:number; protocol_filter?:string; work_unit?:string; waiting_for?:string[]
  phase_seconds?:Record<string,number>; pilot_budget?:{cap:number;remaining:number|null}
  settings?:ExperimentSettings
  split?:string; sample_file?:string; sample_basis?:string; method_count?:number; repeats?:number
  requirements?:Record<string,string>; missing_inputs?:string[]; compatibility_warnings?:string[]; download_allowance_mb?:number
  estimate_basis?:string; full_work_seconds?:number
  comparison?:{seconds:{local:number;opensandbox:number};suggested:string;transfer_seconds:number}
  full_fallback?:boolean; declined?:boolean; fixed_blocks?:boolean; workspace_scale?:Scale
  statistical_minimum?:number; iid_margin?:number; confidence?:number; planned_epochs?:number; planned_batch?:number
  protocol_changes?:string[]; block_size?:number; adaptive_max?:number
  history?:{fixed_seconds:number; seconds_per_sample:number; runs:string[]}
  requested_samples?:number; scale_policy?:Scale; capacity?:number; strategy?:Workspace['strategy']; preview_sha256?:string
  claim:string; claim_ids?:string[]; goal_outputs?:Record<string,{path:string;key?:string}>; plan_id:string; execution_claim:string; status:'needs_approval'|'ready'|'blocked'|'needs_pilot'|'needs_download'|'waiting_reservation'
  primary_samples?:number; auxiliary_samples?:number
  executor:string; scope:string; evidence_kind:string; reasons:string[]; approved?:boolean; protocol:string
  samples:number; planned_samples:number; methods:number; seed:number; minimum:number; rate?:number; pilot_run?:string
  estimated_compute_seconds?:number; deadline?:number; download_left_mb:number; download_mb?:number; sharded?:boolean
  resources:{cpu?:number; memory_available?:number; disk_free?:number}
}

export const evidenceVersion = 5

export interface Evidence {
  liveTiming?:{phase:string;retries:number;phases:Record<string,number>}
  blockDigest?:string; blockedClaims?:string[]; waiting?:string
  preparation?:{action:string; success:boolean; seconds:number; started_at:number}[]
  attempts?:{path:string; error?:string; source?:string; failure_code?:string}[]
  planningVersion?: number; restartRequired?:boolean
  preflight?:ExperimentPlan
  compute?:{limit:number;used:number;remaining:number|null;closing:boolean;exhausted:boolean;active:string[];latest?:string}
  uploadGrants?:number
  managedUploads?:boolean
  uploadExpires?:number; uploadFiles?:string[]
  coverage?:Record<string,{required:boolean;plan?:string;run?:string;produced:boolean;complete:boolean;checked:boolean;
    candidate?:{run:string;path:string;sha256:string};review_id?:string;associated?:boolean}>
  portfolio?:{digest:string; pending:string[]; waiting?:string[]; fallbacks?:string[]; issues:string[]; seconds:number|null; download_mb:number; reserve_seconds:number}
  plans?: ExperimentPlan[]
  downloadRequests?:Evidence['materials']
  materials?: {kind?:string; path:string; source?:string; version?:string; size:number; status?:string; preview?:string; error?:string; checked_at?:string;
    partial?:boolean; expired?:boolean; required?:boolean; failure_code?:string; required_count?:number; ready_count?:number
    members?:{path:string;label:string;preview?:string;size:number;status?:string;error?:string;required?:boolean;expired?:boolean;location?:string}[]
    location?:string;cache_hit?:boolean;route?:{local_seconds?:number;remote_seconds?:number;upload_basis?:string}
    review?:{digest:string; bytes:number; free:number; allowed?:boolean}}[]
  taskId?: string; enabled?: boolean; binding: {pushes?: number}; blocked?: string
  workflow?: {stages: Stage[]; passed: number; results: Record<string,string>; deviations?:string[]; finalReport?: string | null
    completion?:{total:number;pipeline:number;plan:number;original:number}}
  contract: {objective?: string; success_conditions?: string[]; required_outputs?: string[]; authoritative_documents?: string[]}
  phases: Record<string, boolean>; claims: {id: string; description: string; type: string; title?:string; depends_on?:string[]; parent_claim?:string; metrics?:Record<string,string>}[]
  checks: {claim_id: string; passed: boolean; kind: string; metric?:string; basis?:string; tolerance_source?:string; run_id?:string; created_at?: string; details: {
    actual?: number; expected?: number; absolute_difference?: number; effective_tolerance?: number
    evidence?: string; path?: string; evidence_precheck?: string
  }}[]
  mappings: {claim_id: string; code?: string[]; data?: string[]; configs?: string[]}[]
  runs: Run[]; files: Record<string, number>
}

export const basename = (path: string) => path.split(/[\\/]/).filter(Boolean).pop() || path
export const pathFor = (id: string) => `/api/sessions/${id}`
export const size = (bytes: number) => bytes < 1024 ? `${bytes} B` : bytes < 1048576 ? `${(bytes/1024).toFixed(1)} KB` : `${(bytes/1048576).toFixed(1)} MB`

export function capacity(bytes?:number|null) {
  if (bytes == null) return t('未知')
  return bytes >= 1e9 ? `${(bytes/1e9).toFixed(1)} GB` : `${(bytes/1e6).toFixed(1)} MB`
}

export class ApiError extends Error {
  constructor(message:string, readonly code?:string, readonly stage?:string, readonly httpStatus?:number) {
    super(message)
  }
}

export async function api<T>(url: string, body?: unknown, method = 'POST'): Promise<T> {
  const response = await fetch(url, body === undefined ? {} : {
    method, headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
  })
  const result = await response.json()
  if (!response.ok) throw new ApiError(typeof result.detail === 'string' ? result.detail : '请求失败，请检查输入和服务状态',result.code,result.stage,result.http_status)
  return result
}

export function useRead<T>(url: string, interval = 0, revision = 0): {data?: T; error?: string} {
  const [result, setResult] = useState<{url: string; data?: T; error?: string}>()
  useEffect(() => {
    if (!url) return
    let open = true
    let timer: number
    async function read() {
      try {
        const data = await api<T>(url)
        if (open) setResult({url, data})
      } catch (error) {
        if (open) setResult(previous => ({url, data: previous?.url === url ? previous.data : undefined, error: (error as Error).message}))
      }
      if (open && interval) timer = window.setTimeout(read, interval)
    }
    read()
    return () => { open = false; clearTimeout(timer) }
  }, [url, interval, revision])
  return result?.url === url ? result : {}
}

const Markdown = lazy(() => import('./Markdown'))

export function RichText({text}: {text: string}) {
  return <div className="markdown"><Suspense fallback={text}><Markdown text={text}/></Suspense></div>
}

export function Modal({title, close, children, wide}: {title: string; close: () => void; children: ReactNode; wide?: boolean}) {
  useEffect(() => {
    const key = (event: KeyboardEvent) => { if (event.key === 'Escape') close() }
    window.addEventListener('keydown', key)
    return () => window.removeEventListener('keydown', key)
  }, [close])
  return <div className="overlay" onMouseDown={event => { if (event.target === event.currentTarget) close() }}>
    <section className={'modal' + (wide ? ' wide' : '')} role="dialog" aria-modal="true" aria-label={title}>
      <header><strong>{title}</strong><button className="icon" aria-label={t('关闭')} onClick={close}><X/></button></header>
      {children}
    </section>
  </div>
}
