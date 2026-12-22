import { useEffect, useSyncExternalStore } from 'react'
import { Languages } from 'lucide-react'
import { english } from './messages'

const key = 'paper-language'
const preference = () => localStorage.getItem(key) || 'zh'
export function language() {
  const selected = preference()
  return selected==='system' ? (navigator.language.startsWith('zh') ? 'zh' : 'en') : selected==='en' ? 'en' : 'zh'
}

export const languageRequest = () => ({language:language()})

function subscribe(update:()=>void) {
  const events = ['paper-language','languagechange','storage']
  events.forEach(event => window.addEventListener(event,update))
  return () => events.forEach(event => window.removeEventListener(event,update))
}

export function useLanguage() {
  const current = useSyncExternalStore(subscribe,language)
  useEffect(() => {document.documentElement.lang = current==='zh' ? 'zh-CN' : 'en'},[current])
  return current
}

export function LanguagePicker() {
  const current = useLanguage()
  const value = useSyncExternalStore(subscribe,preference)
  return <label className="language-picker"><Languages/>{current==='en' ? 'Language' : '界面语言'}
    <select aria-label="Language / 语言" value={value} onChange={event => {
      localStorage.setItem(key,event.target.value)
      window.dispatchEvent(new Event('paper-language'))
    }}>
      <option value="system">{current==='en' ? 'System' : '跟随系统'}</option>
      <option value="zh">简体中文</option><option value="en">English</option>
    </select>
  </label>
}

export function t(label:string) {
  if (language()!=='en' || !label) return label
  if (Object.hasOwn(english,label)) return english[label]
  if (label.startsWith('Python 版本不满足 ')) return label.replace('Python 版本不满足 ','Python version does not satisfy ').replace(/ 的声明$/, '')
  if (label.startsWith('缺少必要材料：')) return english['缺少必要材料：'] + label.slice('缺少必要材料：'.length)
  return label.replace(/^当前预算或资源不足以完成全量实验。是否仅本次改用智能规划，执行 (\d+\/\d+) 条样本？$/, 'Full scope is infeasible. Run $1 samples with smart planning for this experiment only?')
}

