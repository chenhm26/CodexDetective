import { useState } from 'react'
import { Button } from 'framework7-react'
import { Copy } from 'lucide-react'

// The native checks in a disclosure only run when the user asks to see them.
export function Disclosure({title,children}){
  const [open,setOpen]=useState(false)
  return <details onToggle={event=>setOpen(event.currentTarget.open)}>
    <summary>{title}</summary>
    {open&&children}
  </details>
}

export function CopyAction({label,text,hint,success,primary=false}){
  const [feedback,setFeedback]=useState(null)
  async function copy(){
    try{
      await navigator.clipboard.writeText(text)
      setFeedback('copied')
    }catch{setFeedback('manual')}
  }
  return <div className="copy-action">
    <Button fill={primary} type="button" onClick={copy}><Copy aria-hidden="true"/>{label}</Button>
    <span role="status">{feedback==='manual'?'无法访问剪贴板，请手动复制下方文字。':
      feedback==='copied'?success:hint}</span>
    {feedback==='manual'&&<p>{text}</p>}
  </div>
}
