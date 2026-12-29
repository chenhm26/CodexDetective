import { useLayoutEffect, useRef } from 'react'
import { X } from 'lucide-react'

export function useModal() {
  const ref=useRef(null)
  // Close while the dialog is still attached so the browser restores focus.
  useLayoutEffect(()=>{
    const dialog=ref.current
    dialog.showModal()
    return ()=>dialog.close()
  },[])
  return ref
}

export function Dialog({title,close,children,variant='',actions}) {
  const ref=useModal()
  return <dialog ref={ref} className={'toolbox '+variant} aria-label={title}
    onCancel={e=>{e.preventDefault();close()}}>
    <div className="tool-head">
      <h2>{title}</h2>{actions}<button className="tool-close" aria-label="关闭" onClick={close}><X/></button>
    </div>
    {children}
  </dialog>
}
