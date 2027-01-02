import { createContext, useContext, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { Check } from 'lucide-react'
import { formatSpeed, isRemote, miniActivity } from './sessions.mjs'
import { linuxMenuState } from './desktop.mjs'
import './mini-activity.css'

const Activity=createContext(null)

export function ActivityCount(){
  const {data,show,hide,open,trigger}=useContext(Activity)
  const value=data.count??'—'
  return <button type="button" ref={trigger} className="mini-active" aria-expanded={open}
    aria-label="查看活动会话" data-wide={data.count>=100||undefined}
    aria-description={data.count==null?data.empty:(data.label==='本机'?'远程不可用，本机':'')+'活动会话 '+value+' 个'}
    onClick={e=>open&&e.nativeEvent.pointerType==='touch'?hide():show(e.detail===0)} onKeyDown={e=>{
      if(e.key==='ArrowDown'){e.preventDefault();show(true)}
    }}>
    {data.label} <b>{value}</b>
  </button>
}

function activityStatus(row){
  if(row.activity==='approval')return '等待确认'
  if(row.activity==='tool')return '执行工具'
  if(!Number.isFinite(row.rate)||isRemote(row)&&!Number.isSafeInteger(row.minute_tokens))
    return isRemote(row)?'未计速':'等待输出'
  return null
}

function ActivityList({data,following,select}){
  function move(e){
    if(!['ArrowDown','ArrowUp','Home','End'].includes(e.key))return
    const buttons=[...e.currentTarget.querySelectorAll('button')]
    if(!buttons.length)return
    e.preventDefault()
    const i=buttons.indexOf(e.target)
    const next=e.key==='Home'?0:e.key==='End'?buttons.length-1:i+(e.key==='ArrowDown'?1:-1)
    buttons[(next+buttons.length)%buttons.length].focus()
  }
  return <section className="mini-activity-list" aria-label="活动会话" onKeyDown={move}>
    {!data.count?<p role="status">{data.empty}</p>:data.groups.map(group=>
      <section key={group.name} aria-label={group.name} className="activity-project">
        <h3 title={group.name}>{group.name}</h3>
        {group.rows.map(row=>{
          const current=row.key===following
          const status=activityStatus(row)
          return <button type="button" key={row.key} className="activity-row" aria-pressed={current}
            aria-label={(current?'取消跟随 ':'跟随 ')+row.name} title={group.name+' · '+row.name}
            aria-description={status??formatSpeed(row.rate)+' tok/s'}
            onClick={()=>select(current?null:row)}>
            {current&&<Check aria-hidden="true"/>}
            <span className="activity-title">{row.name}</span>
            {status?<span className={row.activity==='approval'?'warning':undefined}>{status}</span>:
              <span className="activity-rate"><b>{formatSpeed(row.rate)}</b> tok/s</span>}
          </button>
        })}
      </section>)}
  </section>
}

// The offline dialog can paint outside its own bounds. The desktop host
// instead grows the existing WebView, keeping the original widget anchored.
function previewPlacement(el,height){
  const r=el.getBoundingClientRect()
  const width=Math.min(360,innerWidth-12)
  const left=Math.min(innerWidth-width-6,Math.max(6,r.x+(r.width-width)/2))
  const top=Math.min(innerHeight-height-6,Math.max(6,r.y+(r.height-height)/2))
  if(innerWidth-r.right>=width||r.x>=width){
    const right=innerWidth-r.right>=width
    return {side:right?'right':'left',list:{top:top-r.y,left:right?r.width:-width,width,height,
      '--tip':(r.y+r.height/2-top)+'px'}}
  }
  const below=innerHeight-r.bottom,above=r.top
  const down=below>=height||below>=above
  const h=Math.min(height,down?below:above)
  if(h<64)return {side:'inside'}
  return {side:down?'bottom':'top',list:{top:down?r.height:-h,left:left-r.x,width,height:h}}
}

function desktopPlacement(view){
  if(!view||view.side==='inside')return view
  const {side,width,height,top,panelHeight}=view
  const percent=n=>n*100+'%'
  return {side,face:{width:percent(width),height:percent(height),top:percent(top),
    [side==='right'?'left':'right']:0},
    list:{width:percent(1-width),height:percent(panelHeight),top:percent((1-panelHeight)/2),[side]:0,
      '--tip':percent((top+height/2-(1-panelHeight)/2)/panelHeight)}}
}

export function MiniStage({table,following,select,bridge,hovered,dragging,bindings,panel,resize,children}){
  const root=useRef(null),trigger=useRef(null),focus=useRef(false)
  const previous=useRef(0)
  const [open,setOpen]=useState(false)
  const [dismissed,dismiss]=useState(false)
  const [layout,place]=useState(null)
  const data=miniActivity(table)
  // Reserve a second line for long titles. The list scrolls only after it
  // reaches the host's height limit, or if the screen is unusually narrow.
  const wrapped=data.groups.reduce((n,g)=>n+g.rows.filter(row=>row.name.length>16).length,0)
  const height=Math.min(380,Math.max(64,14+data.groups.length*34+data.count*28+wrapped*18))
  const visible=open&&!panel
  const requested=visible?height:0
  // The Linux companion sends a fresh snapshot when visible rows change.
  const snapshot=useRef('')
  const twin=bridge?.platform==='linux'&&!!window.detectiveHost
  useLayoutEffect(()=>{
    if(!twin)return
    window.twinRows=()=>({keyboard:focus.current,empty:data.empty,groups:data.groups.map(g=>({
      name:g.name,rows:g.rows.map(row=>({key:row.key,label:(following===row.key?'✓ ':'')+row.name,
        speed:activityStatus(row)??(formatSpeed(row.rate)+' tok/s')}))
    }))})
    const rows=visible?JSON.stringify([data.empty,window.twinRows().groups]):''
    if(rows&&snapshot.current&&snapshot.current!==rows)
      bridge.postMessage({id:3,action:'mini.activity',height})
    snapshot.current=rows
    const choose=({data:v})=>{
      if(!v?.twinDone)return
      hide()
      const row=data.groups.flatMap(g=>g.rows).find(row=>row.key===v.key)
      if(row)select(following===row.key?null:row)
      if(v.focus)trigger.current?.focus()
    }
    bridge.addEventListener('message',choose)
    return ()=>{bridge.removeEventListener('message',choose);delete window.twinRows}
  })
  function changeMenu(reason){
    const next=linuxMenuState(reason,hovered)
    if(!next.open)focus.current=false
    dismiss(next.dismissed)
    setOpen(next.open)
  }
  function show(keyboard){
    if(twin&&open&&keyboard)bridge.postMessage({id:3,action:'mini.activity',height})
    focus.current=keyboard&&!layout
    if(twin)changeMenu('activate')
    else {dismiss(false);setOpen(true)}
    if(keyboard&&layout)root.current.querySelector('.activity-row')?.focus()
  }
  function close(){
    focus.current=false
    setOpen(false)
  }
  useEffect(()=>{
    if(panel){
      if(twin)changeMenu('dismiss')
      else close()
      return
    }
    if(dragging){
      // A completed move is not an invitation to open the list. An explicit
      // click or leaving and hovering again will still open it normally.
      if(!open)dismiss(true)
      return
    }
    if(!hovered)dismiss(false)
    if(dismissed||hovered===open||twin&&open)return
    const timer=setTimeout(()=>{
      if(hovered)setOpen(true)
      else if(!root.current?.querySelector('.mini-activity-list :focus-visible'))close()
    },hovered?220:240)
    return ()=>clearTimeout(timer)
  },[panel,hovered,dismissed,dragging])
  useLayoutEffect(()=>{
    if(!bridge)return
    function receive({data}){
      if(twin&&typeof data?.miniVisible==='boolean'){
        previous.current=0
        changeMenu('window')
        return
      }
      if(!data||!('miniActivity' in data))return
      place(desktopPlacement(data.miniActivity))
      // A system resize or tray restore also retracts the extension.
      if(data.miniActivity===null&&previous.current){
        previous.current=0
        close()
      }
    }
    bridge.addEventListener('message',receive)
    return ()=>bridge.removeEventListener('message',receive)
  },[bridge])
  useLayoutEffect(()=>{
    if(!bridge){
      if(!requested){place(null);return}
      const update=()=>place(previewPlacement(root.current,requested))
      update()
      window.addEventListener('resize',update)
      const observer=new MutationObserver(update)
      observer.observe(root.current.parentElement,{attributes:true,attributeFilter:['style']})
      return ()=>{observer.disconnect();window.removeEventListener('resize',update)}
    }
    if(!dragging&&previous.current!==requested){
      previous.current=requested
      bridge.postMessage({id:3,action:'mini.activity',height:requested})
    }
  },[bridge,requested,dragging])
  useLayoutEffect(()=>()=>{
    if(bridge&&previous.current)bridge.postMessage({id:3,action:'mini.activity',height:0})
  },[bridge])
  useLayoutEffect(()=>{
    if(!visible||!layout||!focus.current)return
    const first=root.current.querySelector('.activity-row')
    first?.focus()
    focus.current=false
  },[visible,layout])
  function hide(){
    if(twin)changeMenu('dismiss')
    else {dismiss(hovered);close()}
  }
  useEffect(()=>{
    if(!visible)return
    function escape(e){
      if(e.key!=='Escape'||e.isComposing||e.defaultPrevented)return
      e.preventDefault()
      // WKWebView can keep its active element while AppKit has no key window.
      const list=root.current?.querySelector('.mini-activity-list')
      if(list?.querySelector(':focus')||bridge?.platform==='macos'&&list?.contains(document.activeElement))trigger.current?.focus()
      hide()
    }
    window.addEventListener('keydown',escape)
    return ()=>window.removeEventListener('keydown',escape)
  },[visible,hovered,bridge])
  return <Activity.Provider value={{data,show,hide,open:visible,trigger}}>
    <div ref={root} className="mini-stage" {...bindings}
      onBlurCapture={e=>{
        if(!twin&&!dragging&&!hovered&&!e.currentTarget.contains(e.relatedTarget))close()
      }}>
      <div className="mini-area" style={layout?.face}>
        {children}{resize}
      </div>
      {visible&&layout&&<div className="activity-anchor" data-side={layout.side} style={layout.list}>
        <ActivityList {...{data,following,select}}/>
      </div>}
    </div>
  </Activity.Provider>
}
