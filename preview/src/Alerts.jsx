import { useEffect, useRef, useState } from 'react'
import { Bell, BellOff, ChevronDown, ChevronRight, CircleCheck, Clock3, Gauge, PanelTop,
  Monitor, RefreshCcw, ScanSearch, Search, Star, Wallet, X } from 'lucide-react'
import { alertDigest, alertGroups, alertStep, bannerEnabled, categories, defaults, filterAlerts, notification } from './alerts.mjs'
import { clock, elapsed, sessionLabel } from './sessions.mjs'
import { TaskName } from './Instrument.jsx'
import { Dialog } from './Dialog.jsx'
import { Appearance, Segments, SwitchRow } from './Controls.jsx'
import './alerts.css'

const storageKey='detective.settings.v1'
function loadPrefs(bridge) {
  try {
    const raw=bridge?document.getElementById('root').dataset.settings:localStorage.getItem(storageKey)
    const value=JSON.parse(raw||'{}')
    if(!Array.isArray(value.pins)||!Array.isArray(value.disabled)) return defaults
    return {...defaults,...value,system:!!bridge&&value.system===true}
  } catch {
    return defaults
  }
}

export function useAlerts(data,bridge) {
  const [prefs,setPrefs]=useState(()=>loadPrefs(bridge))
  const [open,setOpen]=useState(false)
  const [closing,setClosing]=useState(null)
  const [error,setError]=useState('')
  const [recent,setRecent]=useState([])
  const [current,setCurrent]=useState([])
  const [arrival,setArrival]=useState([])
  const last=useRef(null)
  const now=Math.floor(Date.now()/1000)
  const muted=prefs.muteUntil>now
  useEffect(()=>{
    if(!bridge?.addEventListener) return
    function receive({data}){
      if(data?.showAlerts) setOpen(true)
      if(typeof data?.closePrompt==='boolean') setClosing(data.closePrompt?{}:null)
      if(data?.closeError) setClosing(old=>old&&{error:data.closeError})
      if(data?.closeAction) setPrefs(old=>(old.closeAction??'ask')===data.closeAction?
        old:{...old,closeAction:data.closeAction})
      if(data?.systemDenied) setPrefs(old=>({...old,system:false}))
      if(data?.monitorError) setError(data.monitorError)
    }
    bridge.addEventListener('message',receive)
    return ()=>bridge.removeEventListener('message',receive)
  },[bridge])
  useEffect(()=>{
    // Derive events from the full feed. Changing a filter, threshold or mute never replays old events.
    const before=last.current
    const result=alertStep(before?.result,data,prefs)
    last.current={result,prefs}
    setCurrent(result.current)
    if(before?.prefs!==prefs) return
    if(result.recent.length) setRecent(old=>[...result.recent,...old].slice(0,20))
    const at=Math.floor(Date.now()/1000)
    if(result.events.length&&bannerEnabled(prefs,at)&&!document.hidden)
      setArrival(result.events.map(e=>e.id))
    const kind=notification(result.events,prefs,at)
    if(bridge&&kind){
      try {bridge.postMessage({id:2,action:'notice',kind})}
      catch {setError('系统通知未发出')}
    }
  },[data,prefs,bridge])
  function chooseClose(choice,remember=false){
    if(!closing||closing.pending) return
    // Let the host save and acknowledge before dismissing or actually exiting.
    const value=remember&&choice!=='cancel'?{...prefs,closeAction:choice}:null
    setClosing({pending:true})
    try {
      bridge.postMessage({id:4,action:'window.choose',choice,value})
    } catch {
      setClosing({error:'无法连接桌面窗口，请重试。'})
    }
  }
  function updatePrefs(patch) {
    if(patch.pins?.length>64){
      setError('最多收藏 64 个会话，请先取消一些收藏。')
      setOpen(true)
      return
    }
    const value={...prefs,...patch}
    setError('')
    setPrefs(value)
    try {
      if(bridge) bridge.postMessage({id:1,action:'preferences',value})
      else localStorage.setItem(storageKey,JSON.stringify(value))
    } catch {
      if(patch.closeAction){
        setPrefs(prefs)
        setError('关闭选项未保存，请重试。')
      }else setError('本次修改仅在当前窗口内有效')
    }
  }
  const visible=recent.filter(e=>!prefs.disabled.includes(e.kind))
  function readItems(items){
    const ids=new Set(items.map(e=>e.id))
    setRecent(old=>old.map(e=>ids.has(e.id)?{...e,read:true}:e))
  }
  function markRead(item){
    if(!item.read&&['done','restored'].includes(item.kind)) readItems([item])
  }
  const pending=[...visible.filter(e=>!e.read),...current]
  return {prefs,updatePrefs,closing,chooseClose,open,setOpen,muted,now,error,desktop:!!bridge,mac:bridge?.platform==='macos',arrival,pending,
    current,recent:visible,markRead,readItems,clear:()=>setRecent([]),count:pending.length}
}

export function AlertButton({center}) {
  const {count,error,muted,setOpen}=center
  const label=(count?count+' 条提醒':'提醒与偏好')+(muted?' · 已静音':'')
  return <button className="alert-button" title={error||label} aria-label={label}
    onClick={()=>setOpen(true)}>{muted?<BellOff/>:<Bell/>}
    {(error||count>0)&&<b>{error?'!':count>99?'99+':count}</b>}<span>{count?'条提醒':'提醒'}</span></button>
}

const symbols={done:CircleCheck,stall:Clock3,low:Wallet,slow:Gauge,diff:ScanSearch,restored:RefreshCcw,many:Bell}
const destinations={done:'查看任务',stall:'查看任务',low:'查看额度',restored:'查看额度',diff:'核对模型',slow:'查看趋势'}
export function KindIcon({kind}){
  const Icon=symbols[kind]
  return <span className="kind-icon" data-kind={kind}><Icon aria-hidden="true"/></span>
}

function AlertRow({item,jump,compact,grouped,pins}){
  const {kind,detail,read,session,time}=item
  const recent=kind==='done'||kind==='restored'
  const label=grouped&&kind==='stall'?elapsed(item.wait)+'无输出':categories[kind]
  const text=grouped&&session?sessionLabel(session):detail
  const project=session?.project
  const pinned=session&&pins.includes(session.key)
  const full=[label,pinned&&'已收藏',project,text,read&&'已读'].filter(Boolean).join(' · ')
  return <button className={'alert-item '+kind} title={full} data-read={read||undefined}
    aria-label={full} onClick={()=>jump(item)}>
    {!grouped&&<KindIcon kind={kind}/>}
    <span className="alert-copy">
      <span className="alert-label"><strong>{label}</strong>
        {pinned&&<Star/>}{project&&<span>{project}</span>}
      </span>
      {compact?<TaskName name={text}/>:<span>{text}</span>}</span>
    {read&&<small>已读</small>}
    {recent&&!compact&&<time>{clock(time)}</time>}<ChevronRight aria-hidden="true"/>
  </button>
}

export function AlertList({items,jump,pins=[],compact=false,group=false,filtered=false}){
  if(!group) return items.map(item=><AlertRow key={item.id} {...{item,jump,compact,pins}}/>)
  return alertGroups(items).map(({kind,items:rows})=>{
    if(rows.length<4) return <AlertList key={kind} items={rows} {...{jump,compact,pins}}/>
    const info=alertDigest(rows)
    return <details key={kind} className="alert-group" open={filtered||undefined}>
      <summary><KindIcon kind={kind}/><span className="alert-copy"><strong>{info.title}</strong>
        <span>{info.detail}</span></span><ChevronDown aria-hidden="true"/></summary>
      {rows.map(item=><AlertRow key={item.id} grouped {...{item,jump,compact,pins}}/>)}
    </details>
  })
}

export function useAlertBanner({arrival,pending},returnFocus){
  const [ids,setIds]=useState([])
  const banner=useRef(null)
  const focused=useRef(false)
  // A banner belongs to the current view. Never replay it after closing a dialog or the mini window.
  const last=useRef(arrival)
  useEffect(()=>{
    if(last.current===arrival) return
    last.current=arrival
    setIds(old=>[...new Set([...arrival,...old])])
  },[arrival])
  useEffect(()=>{
    if(!ids.length) return
    const timer=setTimeout(()=>{
      if(!focused.current&&!banner.current?.matches(':hover')) setIds([])
    },7000)
    return ()=>clearTimeout(timer)
  },[ids])
  const items=pending.filter(item=>ids.includes(item.id))
  function dismiss(){
    returnFocus?.current?.focus()
    focused.current=false
    setIds([])
  }
  const resume=()=>setIds(old=>old.length?[...old]:old)
  // Focus left on the ordinary mini bell must not pin a later notification.
  const bindings={ref:banner,onMouseLeave:resume,
    onFocus:()=>{focused.current=items.length>0},
    onBlur:()=>{focused.current=false;resume()},
    onKeyDown:e=>{if(e.key==='Escape') dismiss()}}
  return {items,dismiss,bindings}
}

export function AlertBanner({center,jump}){
  const {items,dismiss,bindings}=useAlertBanner(center)
  if(!items.length) return null
  const {kind,title,detail}=alertDigest(items)
  function visit(){
    dismiss()
    if(items.length===1) jump(items[0])
    else center.setOpen(true)
  }
  const action=items.length>1?'查看全部':destinations[kind]
  return <section {...bindings} className="alert-banner" aria-label="新提醒" data-kind={kind}>
    <button className="banner-open" aria-label={'查看提醒 '+title+' '+detail+' '+action} onClick={visit}>
      <KindIcon kind={kind}/>
      <span className="alert-copy" role="status"><strong>{title}</strong><TaskName name={detail}/></span>
      <span className="banner-action">{action}<ChevronRight aria-hidden="true"/></span>
    </button>
    <button aria-label="收起横幅" title="收起横幅，保留提醒" onClick={dismiss}><X/></button>
  </section>
}

function AlertLog({center,jump,failed,filters,setFilters}){
  const {query,onlyPins}=filters
  const input=useRef(null)
  const {pins}=center.prefs
  const filtered=onlyPins||!!query.trim()
  const recent=filterAlerts(center.recent,query,onlyPins,pins)
  const current=filterAlerts(center.current,query,onlyPins,pins)
  const unread=recent.filter(e=>!e.read)
  const total=center.recent.length+center.current.length
  const count=recent.length+current.length
  function update(changes){
    input.current.closest('dialog').scrollTop=0
    setFilters({...filters,...changes})
  }
  return <div className="alert-log">
    {(total>0||filtered)&&<div className="alert-filters">
      <div className="search-tools">
        <label><Search/><input ref={input} type="search" placeholder="任务、项目、设备、类型" aria-label="搜索提醒"
          value={query} onChange={e=>update({query:e.target.value})}/></label>
        <button aria-label="只看收藏提醒" title="只看收藏任务的提醒" aria-pressed={onlyPins}
          onClick={()=>update({onlyPins:!onlyPins})}><Star/>收藏</button>
      </div>
      {filtered&&<div className="alert-matches"><span role="status">匹配 {count} / {total} 条</span>
        <button onClick={()=>{update({query:'',onlyPins:false});input.current.focus()}}>重置筛选</button></div>}
    </div>}
    {failed&&<p>已断开，等待重连后继续判断。</p>}
    {recent.length>0&&<>
      <h3>本次运行 <small>{unread.length?unread.length+' 条未读':filtered?'已读':'全部已读'}</small>
        {unread.length>0&&<button onClick={()=>center.readItems(unread)}>{filtered?'标为已读':'全部已读'}</button>}
        {!filtered&&<button onClick={center.clear}>清除记录</button>}</h3>
      <AlertList items={recent} {...{jump,pins,filtered}} group/>
    </>}
    {current.length>0&&<>
      <h3>当前提醒 <small>{current.length} 条{!filtered&&' · 所有监控会话'}</small></h3>
      <AlertList items={current} {...{jump,pins,filtered}} group/>
    </>}
    {!count&&(filtered?<div className="alert-empty">
      <p>没有匹配的提醒</p>
      <span>{onlyPins&&!pins.length?'在实时会话里点星标收藏任务。':'试试其他关键词，或重置筛选查看全部。'}</span>
    </div>:!failed&&<p>暂无提醒记录。</p>)}
  </div>
}

export function AlertPanel({center,jump,failed,appearance,setAppearance}) {
  const {prefs,updatePrefs,setOpen,muted,now,error,desktop,current,recent}=center
  const [settings,setSettings]=useState(center.open==='settings'||(!current.length&&!recent.length&&!failed))
  const [filters,setFilters]=useState({query:'',onlyPins:false})
  function switchView(value,e) {
    e.currentTarget.closest('dialog').scrollTop=0
    setSettings(value)
  }
  function enable(id,enabled){
    updatePrefs({disabled:enabled?prefs.disabled.filter(k=>k!==id):[...prefs.disabled,id]})
  }
  const tabs=<Segments label="提醒视图" className="alert-views" value={settings} onChange={switchView}
    options={[[false,'提醒记录'],[true,'提醒设置']]}/>
  return <Dialog title="提醒与偏好" actions={tabs} variant="alert-panel" close={()=>setOpen(false)}>
    {error&&<p role="alert">{error}</p>}
    {!settings?<AlertLog {...{center,jump,failed,filters,setFilters}}/>:<div className="alert-options">
      <Appearance value={appearance} setValue={next=>{
        setAppearance(next)
        if(center.mac) updatePrefs({appearance:next})
      }}/>
      {desktop&&!center.mac&&<div className="limits close-setting">
        <label>关闭主窗口时
          <select value={prefs.closeAction??'ask'} onChange={e=>updatePrefs({closeAction:e.target.value})}>
            <option value="ask">每次询问</option>
            <option value="tray">最小化到托盘并显示悬浮小窗</option>
            <option value="exit">直接退出</option>
          </select>
        </label>
      </div>}
      {desktop&&<div className="alert-channels">
        <SwitchRow icon={RefreshCcw} label="启动时检查更新" description="只查版本，下载前由你确认"
          checked={prefs.autoCheck!==false} onChange={autoCheck=>updatePrefs({autoCheck})}/>
      </div>}
      <h3>提醒方式
        <button onClick={()=>updatePrefs({muteUntil:muted?0:now+3600})}>
          {muted?'取消静音 · 至 '+clock(prefs.muteUntil):'静音 1 小时'}</button>
      </h3>
      <div className="alert-channels">
        <SwitchRow icon={PanelTop} label="窗口内横幅" description="主窗和小窗内提示 7 秒"
          checked={prefs.banner!==false} onChange={banner=>updatePrefs({banner})}/>
        {desktop&&<SwitchRow icon={Monitor} label={center.mac?'Mac 通知':'Windows 通知'} description="仅显示类型，小窗可见时不弹出"
          checked={prefs.system} onChange={system=>updatePrefs({system})}/>}
      </div>
      <p>{muted?'静音期间暂停横幅和系统通知，仍保留提醒记录。':'静音只暂停横幅和系统通知，提醒仍可在窗口中查看。'}</p>
      <h3>提醒类型</h3>
      <div className="alert-kinds">{Object.entries(categories).map(([id,text])=>
        <SwitchRow key={id} label={text} checked={!prefs.disabled.includes(id)} onChange={value=>enable(id,value)}/>
      )}</div>
      <div className="limits">
        <label>无输出超过 <select value={prefs.stall} onChange={e=>updatePrefs({stall:Number(e.target.value)})}>
          {[1,3,5,10,15,30].map(v=><option key={v} value={v}>{v} 分钟</option>)}</select></label>
        <label>余量不高于 <select value={prefs.low} onChange={e=>updatePrefs({low:Number(e.target.value)})}>
          {[5,10,15,20,30].map(v=><option key={v} value={v}>{v}%</option>)}</select></label>
      </div>
      {!failed&&<div aria-live="polite"><AlertList items={current.filter(e=>e.kind==='low')} jump={jump}/></div>}
      <p>无输出只提醒你回去看一眼。已知在运行工具或等待确认的任务会跳过。额度恢复以同一账号的新回报为准。</p>
      <div className="limits"><label>实时布局 <select value={prefs.density} onChange={e=>updatePrefs({density:e.target.value})}>
        <option value="auto">随窗口调整</option><option value="dense">紧凑</option><option value="full">展开</option>
      </select></label></div>
    </div>}
  </Dialog>
}
