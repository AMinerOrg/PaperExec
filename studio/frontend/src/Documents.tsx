import { useEffect, useImperativeHandle, useRef, useState, type ReactNode, type Ref } from 'react'
import { ArrowLeft, ChevronRight, ClipboardList, Download, Ellipsis, FileText, LoaderCircle, Maximize2, Minimize2, Minus, PanelRightClose, Plus, RefreshCw, Search, X } from 'lucide-react'
import { basename, Evidence, Popover, RichText, size, useRead } from './shared'
import { language, t } from './i18n'

interface FileContent {
  text:string; truncated:boolean; binary:boolean; rows?:string[][]; limited?:boolean; tableError?:boolean
}

function TextPreview({url,name}: {url:string; name:string}) {
  const {data,error} = useRead<FileContent>(url)
  const [raw,setRaw] = useState(false)
  if (error) return <p className="error">{error}</p>
  if (!data) return <LoaderCircle className="spin"/>
  if (data.binary) return <p>此格式暂不支持预览，请下载文件。</p>
  let text = data.text
  const markdown = /\.md$/i.test(name)
  const json = /\.json$/i.test(name)
  let malformed = false
  if (json && !raw && !data.truncated) {
    try {text = JSON.stringify(JSON.parse(text),null,2)} catch {malformed = true}
  }
  return <>
    {(markdown || json || data.rows) && <button className="link" onClick={() => setRaw(!raw)}>{raw ? t('返回预览') : t('查看原文')}</button>}
    {data.truncated && <p className="notice">仅预览前 512 KiB，完整内容请下载。</p>}
    {(malformed || data.tableError) && <p className="notice">无法解析文件，已显示原文。</p>}
    {!raw && markdown ? <RichText text={text}/> : !raw && data.rows?.length ? <>
      {data.limited && <p className="hint">最多显示前 200 行数据、50 列。</p>}
      <div className="table-scroll"><table><thead><tr>{data.rows[0].map((cell,index) => <th key={index}>{cell}</th>)}</tr></thead>
        <tbody>{data.rows.slice(1).map((row,index) => <tr key={index}>{row.map((cell,column) => <td key={column}>{cell}</td>)}</tr>)}</tbody>
      </table></div>
    </> : <pre>{text}</pre>}
  </>
}

function Document({base,name,active,back,origin,files}: {base:string; name:string; active:boolean; back:()=>void; origin:string; files?:Evidence['files']}) {
  const [revision,setRevision] = useState(0)
  const [zoom,setZoom] = useState(100)
  const [failed,setFailed] = useState(false)
  const [original,setOriginal] = useState(false)
  const variant = `reproduction-report.${language()}.md`
  const translated = name==='reproduction-report.md' && !!files?.[variant]
  const current = translated && !original ? variant : name
  const url = `${base}/file?name=${encodeURIComponent(current)}`
  const image = /\.(png|jpe?g|gif|webp)$/i.test(name)
  const pdf = /\.pdf$/i.test(name)
  return <section className="document" hidden={!active} role="tabpanel" aria-label={name}>
    <div className="document-tools">
      <button className="link" onClick={back}><ArrowLeft/>{t('返回')}{t(origin)}</button>
      {translated && <button className="link" onClick={() => setOriginal(!original)}>{original ? t('查看译文') : t('报告原文')}</button>}
      {image && <><button className="icon" title={t('缩小')} disabled={zoom<=25} onClick={() => setZoom(zoom-25)}><Minus/></button>
        <button title={t('适应宽度')} onClick={() => setZoom(100)}>{zoom}%</button>
        <button className="icon" title={t('放大')} disabled={zoom>=400} onClick={() => setZoom(zoom+25)}><Plus/></button></>}
      <button className="icon" title={t('刷新文件')} onClick={() => {setFailed(false);setRevision(revision+1)}}><RefreshCw/></button>
      <a className="icon" title={t('下载文件')} aria-label={t('下载文件')} href={url+'&download=true'} download><Download/></a>
    </div>
    <small className="doc-name" title={current}>{current}</small>
    {pdf ? <iframe key={revision} title={name} src={url+'&inline=true#view=FitH'}/> :
      <div className="preview" key={revision}>
        {image ? failed ? <p className="error">图片加载失败，请刷新或下载查看。</p> :
          <img src={url} alt={name} style={{width:`${zoom}%`}} onError={() => setFailed(true)}/> : <TextPreview url={url} name={name}/>}
      </div>}
  </section>
}

export function Artifacts({data,open}: {data:Evidence; open:(path:string)=>void}) {
  const [query,setQuery] = useState('')
  const groups = [t('最终交付'),t('阶段成果'),t('实验结果'),t('其他产物'),t('历史版本')].map(title => ({title,names:[] as string[]}))
  const paths = (key:string) => data.workflow?.stages.find(stage => stage.key===key)?.paths || []
  const archives = new Map(data.workflow?.stages.flatMap(stage => stage.archives.map(name => [name,stage] as const)))
  const results = new Set([...paths('experiment'),...paths('verify')])
  const references = new Set([...(data.contract.authoritative_documents || []),...paths('contract'),
    'materials/manifest.json', ...(data.materials || []).flatMap(item => [item.preview, ...(item.members || []).map(member => member.preview)])])
  const outputs = new Set([...(data.contract.required_outputs || []),'reproduction-report.md',data.workflow?.finalReport])
  for (const name of Object.keys(data.files)) {
    const stage = archives.get(name)
    if (!`${name} ${stage ? t(stage.title) : ''}`.toLowerCase().includes(query.trim().toLowerCase())) continue
    if (references.has(name) && !outputs.has(name) && !archives.has(name) && !results.has(name)) continue
    const historical = stage?.digest && stage.currentArchive!==name
    const group = outputs.has(name) ? 0 : historical ? 4 : stage ? 1 : results.has(name) || name.startsWith('outputs/') || name==='outputs.json' ? 2 : 3
    if (name===data.workflow?.finalReport) groups[group].names.unshift(name)
    else groups[group].names.push(name)
  }
  return <>
    <label className="artifact-search"><Search/><input value={query} onChange={event => setQuery(event.target.value)} placeholder={t('搜索产物')}/></label>
    {groups.every(group => !group.names.length) && <p className="hint">{t('没有匹配的产物')}</p>}
    {groups.filter(group => group.names.length).map(group => <details className="artifact-group" key={group.title} open={group!==groups[4] || !!query.trim()}>
      <summary>{group.title} · {group.names.length}</summary>
      {group.names.map(name => <button className="file" key={name} onClick={() => open(name)}><FileText/><span>
        {group===groups[1] ? t(archives.get(name)!.title) : name}<small>{group===groups[1] && `${name} · `}{size(data.files[name])}</small>
      </span><ChevronRight/></button>)}
    </details>)}
  </>
}

export interface DeskHandle {open:(name:string)=>void}

function useWidth(reading:boolean) {
  const [widths,setWidths] = useState(() => ({home:Number(localStorage.getItem('paper-width-home')) || 380,
    file:Number(localStorage.getItem('paper-width-file')) || 680}))
  const mode = reading ? 'file' : 'home'
  const resize = (width:number) => {
    const sidebar = document.querySelector('.sidebar')?.getBoundingClientRect().width || 0
    const value = Math.max(300,Math.min(Math.round(width),innerWidth-sidebar-480))
    setWidths(previous => ({...previous,[mode]:value}))
    localStorage.setItem('paper-width-'+mode,String(value))
  }
  return {width:widths[mode],resize}
}

interface DeskProps {
  files?:Evidence['files']
  base:string; origin:string; close:()=>void; refresh:()=>void; hidden?:boolean; desk?:Ref<DeskHandle>
  children:(open:(name:string)=>void)=>ReactNode
}

export function DocumentDesk({base,origin,close,refresh,hidden,desk,children,files}:DeskProps) {
  const [names,setNames] = useState<string[]>([])
  const [history,setHistory] = useState<string[]>([])
  const [expanded,setExpanded] = useState(false)
  const active = history.at(-1) || ''
  const {width,resize} = useWidth(!!active)
  const aside = useRef<HTMLElement>(null)
  const drag = useRef({start:0,width:0})
  const strip = useRef<HTMLDivElement>(null)
  function open(name:string) {
    if (name) setNames(previous => previous.includes(name) ? previous : [...previous,name])
    setHistory(previous => [...previous.filter(path => path!==name),name])
  }
  function remove(name:string) {
    setNames(previous => previous.filter(path => path!==name))
    setHistory(previous => previous.filter(path => path!==name))
  }
  useImperativeHandle(desk,() => ({open}),[])
  useEffect(() => {
    strip.current?.querySelector('[aria-selected="true"]')?.scrollIntoView?.({block:'nearest',inline:'nearest'})
  },[active,hidden])
  useEffect(() => {
    if (hidden) setExpanded(false)
    if (hidden || !expanded) return
    const escape = (event:KeyboardEvent) => {
      if (event.key==='Escape' && !document.querySelector('.overlay,.menu-shade')) setExpanded(false)
    }
    window.addEventListener('keydown',escape)
    return () => window.removeEventListener('keydown',escape)
  },[expanded,hidden])
  return <aside hidden={hidden} ref={aside} className={'evidence'+(expanded ? ' expanded' : '')} style={{width}}>
    {!expanded && <div className="resize-panel" role="separator" tabIndex={0} aria-label={t('调整复现面板宽度')} aria-orientation="vertical" aria-valuenow={width}
      title={t('拖动调整宽度，双击恢复默认')} onPointerDown={event => {
        if (event.button!==0 || !aside.current) return
        drag.current = {start:event.clientX,width:aside.current.offsetWidth}
        event.currentTarget.setPointerCapture(event.pointerId)
      }}
      onPointerMove={event => {if (event.currentTarget.hasPointerCapture(event.pointerId)) resize(drag.current.width+drag.current.start-event.clientX)}}
      onDoubleClick={() => resize(active ? 680 : 380)} onKeyDown={event => {
        if (event.key==='ArrowLeft' || event.key==='ArrowRight') {event.preventDefault();resize((aside.current?.offsetWidth || width)+(event.key==='ArrowLeft' ? 24 : -24))}
      }}/>}
    <header>
      <button className={'desk-home'+(!active ? ' selected' : '')} onClick={() => open('')}><ClipboardList/>{t('复现面板')}</button>
      <button className="icon" title={t('刷新记录')} onClick={refresh}><RefreshCw/></button>
      {!!names.length && <Popover label={t('文件标签操作')} trigger={<Ellipsis/>}>{dismiss => <>
        <button disabled={!active || names.length===1} onClick={() => {setNames([active]);setHistory([active]);dismiss()}}>{t('关闭其他标签')}</button>
        <button onClick={() => {setNames([]);setHistory([]);dismiss()}}>{t('关闭全部文件')}</button>
      </>}</Popover>}
      <button className="icon" title={expanded ? t('退出展开') : t('展开复现面板')} onClick={() => setExpanded(!expanded)}>{expanded ? <Minimize2/> : <Maximize2/>}</button>
      <button className="icon" title={t('隐藏复现面板')} onClick={close}><PanelRightClose/></button>
    </header>
    {!!names.length && <div className="doc-tabs" role="tablist" aria-label={t('打开的文件')} ref={strip}>{names.map(name => <div key={name} className={name===active ? 'selected' : ''}>
      <button role="tab" aria-selected={name===active} title={name} onClick={() => open(name)}>{names.some(other => other!==name && basename(other)===basename(name)) ? name : basename(name)}</button>
      <button className="icon" aria-label={'关闭 '+name} onClick={() => remove(name)}><X/></button>
    </div>)}</div>}
    <div className="desk-content" hidden={!!active}>{children(open)}</div>
    {names.map(name => <Document key={name} name={name} files={files} active={name===active} base={base} back={() => open('')} origin={origin}/>)}
  </aside>
}
