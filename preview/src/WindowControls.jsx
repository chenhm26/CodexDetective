import { useLayoutEffect, useRef, useState } from 'react'
import { Copy, Minus, Square, X } from 'lucide-react'
import { Dialog } from './Dialog.jsx'
import './window.css'

const directions=['nw','n','ne','w','e','sw','s','se']

export function ClosePrompt({closing,chooseClose}){
  const [remember,setRemember]=useState(false)
  const primary=useRef(null)
  useLayoutEffect(()=>{primary.current.focus()},[])
  const cancel=()=>chooseClose('cancel')
  return <Dialog title="关闭主窗口" variant="close-prompt" close={cancel}>
    <p>最小化后，悬浮小窗会继续显示速度。单击右下角的托盘图标可返回主窗口。</p>
    <p>直接退出会停止监控。</p>
    <div className="remember-close">
      <label><input type="checkbox" checked={remember} disabled={closing.pending}
        onChange={e=>setRemember(e.target.checked)}/>记住我的选择</label>
      <small>可在「偏好设置」中更改</small>
    </div>
    {closing.error&&<p role="alert" className="warning">{closing.error}</p>}
    <div className="tool-actions">
      <button className="secondary" disabled={closing.pending} onClick={cancel}>取消</button>
      <button className="secondary" disabled={closing.pending} onClick={()=>chooseClose('exit',remember)}>直接退出</button>
      <button className="primary" disabled={closing.pending} ref={primary}
        onClick={()=>chooseClose('tray',remember)}>最小化到托盘</button>
    </div>
  </Dialog>
}

export function WindowResize({start}){
  function press(event,edge){
    if(!event.isPrimary||event.button!==0)return
    event.preventDefault()
    start(edge)
  }
  return <div className="window-resize" aria-hidden="true">
    {directions.map(edge=><span key={edge} style={{gridArea:edge,cursor:edge+'-resize'}}
      onPointerDown={event=>press(event,edge)}/>)}
  </div>
}

export function WindowControls({maximized,compact,command}){
  const size=maximized?'还原窗口':'最大化窗口'
  return <div className="window-controls" role="group" aria-label="窗口控制">
    <button type="button" aria-label="最小化窗口" title="最小化窗口" onClick={()=>command('minimize')}><Minus/></button>
    <button type="button" aria-label={size} title={size} onClick={()=>command('toggle')}>
      {maximized?<Copy/>:<Square/>}
    </button>
    <button type="button" aria-label="关闭窗口" title={compact?'收起到托盘，继续监控':'关闭窗口'}
      onClick={()=>command('close')}><X/></button>
  </div>
}
