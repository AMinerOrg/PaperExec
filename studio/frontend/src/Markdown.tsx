import Markdown from 'react-markdown'
import remarkGfm from 'remark-gfm'

export default function MarkdownContent({text}: {text: string}) {
  return <Markdown remarkPlugins={[remarkGfm]} components={{
    img: ({alt}) => <span>{alt || '图片'}</span>,
    a: ({href, children}) => /^https?:\/\//.test(href || '') ? <a target="_blank" rel="noreferrer" href={href}>{children}</a> : <span>{children}</span>,
  }}>{text}</Markdown>
}
