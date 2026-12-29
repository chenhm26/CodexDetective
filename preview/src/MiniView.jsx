import { useLayoutEffect, useRef, useState } from 'react'
import { Gauge } from 'framework7-react'
import { ArrowLeft, ArrowLeftRight, Bell, BellOff, Check, CheckCircle2, ChevronRight, CircleAlert,
  Crosshair, GripHorizontal, Layers, List, Maximize2, Radio, Search, Star, WifiOff, X } from 'lucide-react'
import { AlertList, KindIcon, useAlertBanner } from './Alerts.jsx'
import { Mascot, TaskName } from './Instrument.jsx'
import { SpeedDigits } from './MotionUI.jsx'
import { useModal } from './Dialog.jsx'
import { scaleFor } from './motion.mjs'
import { alertDigest, categories, freshMeter, quotaLow } from './alerts.mjs'
import { windowName } from './quota.mjs'
import { displayedTask, findSessions, formatSpeed, isRemote, labelState, sessionLabel, taskDetail, taskIdentity } from './sessions.mjs'
import './mini.css'

function MiniDial({rate,combined,paused,stale}){
  const maximum=scaleFor(rate??0)
  const label=rate==null?'暂无速度读数':formatSpeed(rate)+' tok/s，量程 '+maximum+' tok/s'
  return <div className="mini-dial" title={label}>
    <Gauge className="speed-ring" size={112} borderWidth={5}
      value={(rate??0)/maximum} borderColor={rate>0?'var(--chart)':'transparent'} borderBgColor="var(--track)"
      role={rate==null?undefined:'meter'} aria-hidden={rate==null}
      aria-label="近 60 秒输出速度" aria-valuetext={label}
      aria-valuenow={rate??undefined} aria-valuemin={0} aria-valuemax={maximum}/>
    <Mascot {...{rate,combined,paused,stale}}/>
  </div>
}

function MiniQuota({table,prefs}){
  const m=table.meter
  if(table.failed||!m||!Number.isFinite(m.used)) return <span>{table.failed?'额度待更新':'暂无额度回报'}</span>
  const fresh=freshMeter(m,table.time)
  const low=quotaLow(m,table.time,prefs)
  const value=Number((100-m.used).toFixed(1))
  return <span className="mini-quota" data-low={low||undefined}
    title={low?'已达 '+prefs.low+'% 提醒线':undefined}>
    {fresh&&<progress aria-hidden="true" max="100" value={value}/>}
    <span>{!fresh?'上次':''}{windowName(m.minutes)}余 <b>{value}%</b></span>
  </span>
}

function MiniFooter({table,center,bell,open}){
  const {pending,prefs,count,muted}=center
  const {items,dismiss,bindings}=useAlertBanner(center,bell)
  const notice=items.length&&!table.failed?alertDigest(items):null
  const task=items.length===1?items[0].session:null
  const summary=count>1?count+' 条提醒':count===1?categories[pending[0].kind]:muted?'已静音':'提醒中心'
  const Signal=muted?BellOff:Bell
  const hint=notice?notice.title+' · '+notice.detail:pending[0]?.detail||'查看提醒与设置'
  return <div className="mini-bottom" data-notice={notice?.kind} {...bindings}>
    <button ref={bell} className="mini-bell" data-kind={notice?.kind||pending[0]?.kind}
      aria-label={count?'查看 '+count+' 条提醒':'查看提醒与设置'} title={hint} onClick={open}>
      {notice?<><KindIcon kind={notice.kind}/>
        <span className="mini-notice-copy" role="status"><strong>{notice.title}</strong>
          {items.length===1?<span className="mini-notice-detail">
            <TaskName name={task?.name||notice.detail}/>
            {task?.project&&<span> · {task.project}</span>}
          </span>:<span className="mini-notice-all">查看全部</span>}
        </span></>:<><Signal/>{summary}</>}
      <ChevronRight aria-hidden="true"/>
    </button>
    {notice?<button className="mini-dismiss" aria-label="收起小窗提示" title="收起提示，保留提醒"
      onClick={dismiss}><X/></button>:<MiniQuota {...{table,prefs}}/>}
  </div>
}

function MiniStatus({table,combined,selected,rate}){
  const failed=table.failed
  const done=!combined&&selected?.finished
  const caution=!combined&&(selected?.outcome==='aborted'||selected?.activity==='approval')
  const text=failed?'已断开，等待重连':combined?
    table.speeds.count?table.speeds.count+' 个可测':table.rows.length?'暂无可测会话':'暂无会话':
    selected?taskDetail(selected,table.time):'暂无选中会话'
  const Icon=failed?WifiOff:caution?CircleAlert:done?CheckCircle2:Radio
  return <div className="mini-scope" data-long={text.length>10||undefined}>
    <span className={failed||caution?'warning':done?'good':''} title={text}><Icon/><span>{text}</span></span>
    {!failed&&rate!=null&&<span>近 60 秒</span>}
  </div>
}

function MiniTasks({table,pins,following,choose,close,controls}){
  const [query,setQuery]=useState('')
  const rows=table.failed?[]:findSessions(table.rows,query,pins,false)
  return <section className="mini-inbox mini-tasks" aria-label="切换任务">
    <div className="mini-bar">
      <button onClick={close} aria-label="返回速度"><ArrowLeft/></button>
      <label><Search/><input type="search" aria-label="搜索可切换的任务" autoFocus
        value={query} onChange={e=>setQuery(e.target.value)} placeholder="任务、项目、设备"/></label>
      <span role="status">{table.filtered?'筛选内 ':''}{rows.length} 项</span>
      {controls}
    </div>
    <div className="mini-feed" key={query}>
      {!rows.length&&<p>{table.failed?'已断开，等待重连':query?'没有匹配的任务':'当前列表暂无任务'}</p>}
      {rows.map(row=>{
        const pinned=pins.includes(row.key)
        const current=row.key===following
        const source=[isRemote(row)&&row.device,row.project].filter(Boolean).join(' · ')
        const state=labelState(row,table.time)
        const info=[pinned&&'收藏',source,row.name,state].filter(Boolean).join(' · ')
        const speed=row.finished||!Number.isFinite(row.rate)||state==='未计速'?state:formatSpeed(row.rate)+' tok/s'
        return <button key={row.key} className="mini-task" aria-pressed={current} title={info}
          aria-label={'跟随 '+info} onClick={()=>choose(row)}>
          <span className="mini-task-info">
            <TaskName name={row.name}/>
            <small>{pinned&&<Star/>}<span>{source||'本机'}{current?' · 跟随中':''}</span></small>
          </span>
          <span>{speed}</span>{current?<Check/>:<ChevronRight/>}
        </button>
      })}
    </div>
  </section>
}

export function MiniView({table,combined,setCombined,paused,center,restore,followFromMini,busy,error,controls}){
  const [watched,setWatched]=useState(()=>taskIdentity(table.selected))
  const selected=displayedTask(table.rows,table.allRows,table.selected,watched)
  const name=sessionLabel(selected)??'暂无会话'
  const caption=combined?(table.filtered?'筛选会话':'全部会话'):name
  const scopeText=combined?caption:selected?.project||'跟随选中'
  const action=combined?'切换到单条 · '+name:'切换为合计'
  const raw=combined?table.speeds.total:selected?.rate
  const rate=table.failed||!Number.isFinite(raw)?null:Number(formatSpeed(raw))
  const {pending:items,prefs}=center
  const [panel,setPanel]=useState(null)
  const back=useRef(null),bell=useRef(null),switcher=useRef(null),previous=useRef(null)
  const close=()=>setPanel(null)
  function choose(task){
    setWatched(taskIdentity(task))
    followFromMini(task)
    close()
  }
  useLayoutEffect(()=>{
    if(panel==='inbox') back.current?.focus()
    else if(!panel&&previous.current) (previous.current==='tasks'?switcher:bell).current?.focus()
    previous.current=panel
  },[panel])
  const Scope=combined?Layers:Crosshair
  return <main className="mini" aria-label="悬浮监控" data-still={paused||undefined}
    onKeyDown={e=>{
      if(e.key==='Escape'&&panel&&!e.nativeEvent.isComposing){
        e.preventDefault()
        close()
      }
    }}>
    {panel==='tasks'?<MiniTasks table={table} following={combined?null:selected?.key} pins={prefs.pins}
      choose={choose} close={close} controls={controls}/>:panel==='inbox'?<section className="mini-inbox" aria-label="小窗提醒">
      <div className="mini-bar">
        <button ref={back} onClick={close}><ArrowLeft/>返回速度</button>
        <button className="mini-all" disabled={busy} onClick={()=>restore('inbox')}>全部提醒与设置<Maximize2/></button>
        {controls}
      </div>
      <div className="mini-feed">
        {items.length?<AlertList items={items} jump={restore} pins={prefs.pins} compact group/>:<p>{table.failed?'已断开，等待重连':'暂无待查看的提醒'}</p>}
      </div>
    </section>:<>
      <div className="mini-bar">
        <button className="mini-scope-toggle" title={[!combined&&selected?.project,caption,action].filter(Boolean).join(' · ')}
          aria-label={caption+' · '+action}
          onClick={()=>setCombined(!combined,selected)} disabled={combined&&!selected}>
          <Scope/><TaskName name={scopeText}/><ArrowLeftRight/>
        </button>
        <span className="mini-grip" title={controls?'拖动窗口，双击切换大小':'拖动窗口'}><GripHorizontal aria-hidden="true"/></span>
        <button ref={switcher} className="mini-switch" onClick={()=>setPanel('tasks')}
          title="从当前列表选择跟随任务"><List/>换任务</button>
        <button className="restore" title="返回实时监控" aria-label="返回实时监控"
          disabled={busy} onClick={()=>restore(null)}><Maximize2/></button>
        {controls}
      </div>
      <div className="mini-reading">
        {!combined&&selected&&<div className="mini-project" title={name}>
          {prefs.pins.includes(selected.key)&&<Star/>}
          <TaskName name={name}/>
        </div>}
        <div className="mini-number" data-wide={formatSpeed(rate).length>=6||undefined}>
          {rate==null?'—':<SpeedDigits rate={rate} paused={paused}/>}<small>tok/s</small>
        </div>
        <MiniStatus {...{table,combined,selected,rate}}/>
      </div>
      <MiniDial {...{rate,combined,paused}} stale={table.failed}/>
      <MiniFooter {...{table,center,bell}} open={()=>setPanel('inbox')}/>
    </>}
    {error&&<div className="mini-error" role="alert">{error}</div>}
  </main>
}

// The offline example can only move inside its own page. WebView2 handles real windows.
export function MiniPreview(props){
  const ref=useModal()
  const origin=useRef(null)
  function begin(event){
    if(event.button!==0||!event.isPrimary||event.target.closest('button,input,label')) return
    if(!event.target.closest('.mini-bar,.mini-reading,.mini-dial')) return
    const el=event.currentTarget
    const rect=el.getBoundingClientRect()
    origin.current={dx:event.clientX-rect.left,dy:event.clientY-rect.top}
    el.setPointerCapture(event.pointerId)
  }
  function move(event){
    const el=event.currentTarget
    if(!el.hasPointerCapture(event.pointerId)||!origin.current) return
    el.style.setProperty('--left',event.clientX-origin.current.dx+'px')
    el.style.setProperty('--top',event.clientY-origin.current.dy+'px')
  }
  return <dialog ref={ref} aria-label="悬浮小窗预览" className="mini-preview"
    onCancel={event=>{event.preventDefault();props.restore(null)}}
    onPointerDown={begin} onPointerMove={move} onLostPointerCapture={()=>{origin.current=null}}>
    <MiniView {...props}/>
  </dialog>
}
