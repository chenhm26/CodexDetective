import { useLayoutEffect, useRef, useState } from 'react'
import { Gauge } from 'framework7-react'
import { Activity, ArrowLeft, ArrowLeftRight, Bell, BellOff, Check, CheckCircle2, ChevronDown, ChevronRight, CircleAlert, CircleArrowDown,
  Crosshair, GripHorizontal, Layers, List, Maximize2, Pin, PinOff, Radio, Search, Star, Trophy, WifiOff, X } from 'lucide-react'
import { AlertList, KindIcon, useAlertBanner } from './Alerts.jsx'
import { Mascot, TaskName } from './Instrument.jsx'
import { PeakButton, peakHint } from './Leaderboard.jsx'
import { SpeedDigits } from './MotionUI.jsx'
import { LensView, useLensRecord } from './LensView.jsx'
import { StyleButton, StylePicker, useMiniTools } from './MiniStyles.jsx'
import { ActivityCount, MiniStage } from './MiniActivity.jsx'
import { InstrumentView } from './InstrumentView.jsx'
import { CloudView } from './cloud/CloudView.jsx'
import { WeekSun } from './WeekSun.jsx'
import { useModal } from './Dialog.jsx'
import { miniHosts } from './desktop.mjs'
import { scaleFor } from './motion.mjs'
import { miniNotice, freshMeter, quotaLow } from './alerts.mjs'
import { windowName } from './quota.mjs'
import { displayedTask, findSessions, formatSpeed, isRemote, labelState, sessionLabel, taskDetail, taskIdentity } from './sessions.mjs'
import './mini.css'

// The preview lives inside a dialog, so measure the monitor rather than the page.
function useSmallLayout(initial){
  const root=useRef(null)
  const [small,setSmall]=useState(initial)
  useLayoutEffect(()=>{
    const el=root.current
    function measure(){
      if(el.clientWidth) setSmall(el.clientWidth<288||el.clientHeight<148)
    }
    measure()
    const observer=new ResizeObserver(measure)
    observer.observe(el)
    return ()=>observer.disconnect()
  },[])
  return [root,small]
}

function MiniDial({rate,combined,paused,stale,weekReset}){
  const maximum=scaleFor(rate??0)
  const label=rate==null?'暂无速度读数':'近 60 秒 '+formatSpeed(rate)+' tok/s，量程 '+maximum+' tok/s'
  return <div className="mini-dial" title={label}>
    <Gauge className="speed-ring" size={112} borderWidth={5}
      value={(rate??0)/maximum} borderColor={rate>0?'var(--chart)':'transparent'} borderBgColor="var(--track)"
      role={rate==null?undefined:'meter'} aria-hidden={rate==null}
      aria-label="近 60 秒输出速度" aria-valuetext={label}
      aria-valuenow={rate??undefined} aria-valuemin={0} aria-valuemax={maximum}/>
    <Mascot {...{rate,combined,paused,stale}}/>
    {weekReset&&<WeekSun reset={weekReset}/>}
  </div>
}

function MiniQuota({table,prefs,small}){
  const m=table.meter
  if(table.failed||!m||!Number.isFinite(m.used)) return <span>{table.failed?'额度待更新':'暂无额度回报'}</span>
  const fresh=freshMeter(m,table.time)
  const low=quotaLow(m,table.time,prefs)
  const value=Number((100-m.used).toFixed(1))
  const period=windowName(m.minutes)
  const label=(fresh?'':'上次')+period+'余'
  const hint=low?'已达 '+prefs.low+'% 提醒线':''
  let caption=label
  if(small&&!fresh) caption=<>上次<span className="mini-period" data-stale>{period}余</span></>
  else if(small&&m.minutes!==10080) caption=<><span className="mini-period">{period}</span>余</>
  return <span className="mini-quota" data-low={low||undefined}
    title={small?[label+' '+value+'%',hint].filter(Boolean).join(' · '):hint||undefined}>
    {fresh&&<progress aria-hidden="true" max="100" value={value}/>}
    <span>{caption} <b>{value}%</b></span>
  </span>
}

function MiniPin({center,cloud=false,instrument=false}){
  const pinned=center.prefs.miniPinned!==false
  return <button type="button" className={cloud?'mini-pin cloud-pin':'mini-pin'} aria-label="悬浮窗始终置顶" aria-pressed={pinned}
    title={center.desktop?(pinned?'取消悬浮窗置顶':'将悬浮窗置顶'):'预览悬浮窗置顶开关，置顶在桌面版生效'}
    onClick={()=>center.updatePrefs({miniPinned:!pinned})}>
    {pinned||instrument?<Pin fill={pinned&&cloud?'currentColor':'none'}/>:<PinOff/>}
  </button>
}

function MiniFooter({table,center,bell,open,updateVersion,restore,busy,small,status}){
  const {pending,prefs,count,muted,error}=center
  const {items,dismiss,bindings}=useAlertBanner(center,bell)
  const notice=miniNotice(items,table.failed)
  const task=items.length===1?items[0].session:null
  const Signal=error?CircleAlert:muted?BellOff:Bell
  const hint=notice?notice.title+' · '+notice.detail:error||pending[0]?.detail||'查看提醒与设置'
  const hasQuota=!table.failed&&Number.isFinite(table.meter?.used)
  return <div className="mini-bottom" data-notice={notice?.kind} {...bindings}>
    {small&&!notice&&<div className="mini-facts">
      {status}
      {hasQuota&&<MiniQuota {...{table,prefs,small}}/>}
    </div>}
    <button ref={bell} className="mini-bell" data-kind={notice?.kind||(error?'error':pending[0]?.kind)}
      aria-label={error&&!notice?'查看错误':count?'查看 '+count+' 条提醒':'查看提醒与设置'} title={hint} onClick={open}>
      {notice?<><KindIcon kind={notice.kind}/>
        <span className="mini-notice-copy" role="status"><strong>{notice.title}</strong>
          {items.length===1?<span className="mini-notice-detail">
            <TaskName name={task?.name||notice.detail}/>
            {task?.project&&<span> · {task.project}</span>}
          </span>:<span className="mini-notice-all">查看全部</span>}
        </span></>:<><Signal/>
        {error&&!small?<span>查看错误</span>:count>0&&<span className="mini-count">{count>99?'99+':count}</span>}</>}
    </button>
    {!small&&<ActivityCount/>}
    {!notice&&updateVersion&&<button className="mini-update" disabled={busy} onClick={()=>restore('update')}
      aria-label={'查看新版本 '+updateVersion} title={'查看新版本 '+updateVersion}>
      <CircleArrowDown aria-hidden="true"/>新版
    </button>}
    {notice?<button className="mini-dismiss" aria-label="收起悬浮窗提示" title="收起提示，保留提醒"
      onClick={dismiss}><X/></button>:<>
      {!small&&<MiniQuota {...{table,prefs}}/>}
      <MiniPin center={center}/>
    </>}
  </div>
}

function MiniStatus({table,combined,selected,rate,restore,busy,small}){
  const failed=table.failed
  const done=!combined&&selected?.finished
  const caution=!combined&&(selected?.outcome==='aborted'||selected?.activity==='approval')
  const text=failed?'已断开，等待重连':combined?
    table.speeds.count?table.speeds.count+' 个可测':table.rows.length?'暂无可测会话':'暂无会话':
    selected?taskDetail(selected,table.time):'暂无选中会话'
  const tone=failed||caution?'warning':done?'good':''
  if(small){
    const state=failed||combined||!selected||selected.unavailable?text:labelState(selected,table.time)
    return <span className={'mini-scope '+tone} title={text}>
      {state==='有更新'&&rate>0?'有输出':state}
    </span>
  }
  const Icon=failed?WifiOff:caution?CircleAlert:done?CheckCircle2:Radio
  const wide=table.speeds.count>=100||table.peaks?.speed>=100000
  return <div className="mini-scope" data-wide={wide||undefined} data-long={text.length>10||undefined}>
    <span className={tone} title={text}><Icon/><span>{text}</span></span>
    {!failed&&rate!=null&&<span>近 60 秒</span>}
    {combined&&table.peaks&&<PeakButton mini peaks={table.peaks} disabled={busy} open={()=>restore('peaks')}/>}
  </div>
}

function MiniTasks({table,pins,following,choose,close,controls,small,combined,restore,busy,desktop}){
  const [query,setQuery]=useState('')
  const rows=table.failed?[]:findSessions(table.rows,query,pins,false)
  return <section className="mini-inbox mini-tasks" aria-label="切换任务">
    <div className="mini-bar">
      <button onClick={close} aria-label="返回速度"><ArrowLeft/></button>
      {/* Keep the task list next in keyboard order after search. */}
      {controls}
      <label><Search/><input type="search" aria-label="搜索可切换的任务" autoFocus
        value={query} onChange={e=>setQuery(e.target.value)} placeholder={small?'搜索':'任务、项目、设备'}/></label>
      <span role="status">{table.filtered?'筛选内 ':''}{rows.length} 项</span>
    </div>
    <div className="mini-feed" key={query}>
      {small&&!query.trim()&&<div className="mini-choices">
        <button aria-pressed={combined} onClick={()=>choose(null)}>
          <Layers/>{table.filtered?'筛选会话':'全部会话'}{combined&&<Check/>}
        </button>
        {desktop&&table.peaks&&<button aria-label="查看会话排行榜" disabled={busy} onClick={()=>restore('peaks')}>
          <Trophy/>排行榜
        </button>}
      </div>}
      {!rows.length&&<p>{table.failed?'已断开，等待重连':query?'没有匹配的任务':'当前列表暂无任务'}</p>}
      {rows.map(row=>{
        const pinned=pins.includes(row.key)
        const current=row.key===following
        const source=[isRemote(row)&&row.device,row.project].filter(Boolean).join(' · ')
        const state=labelState(row,table.time)
        const info=[pinned&&'收藏',source,row.name,state,peakHint(row.peak)].filter(Boolean).join(' · ')
        const speed=row.finished||!Number.isFinite(row.rate)||state==='未计速'?state:formatSpeed(row.rate)+' tok/s'
        return <button key={row.key} className="mini-task" aria-pressed={current} title={info}
          aria-label={'跟随 '+info} onClick={()=>choose(row)}>
          <span className="mini-task-info">
            <TaskName name={row.name}/>
            <small>{pinned&&<Star/>}<span>{source||'本机'}{current?' · 跟随中':''}</span></small>
          </span>
          <span>{speed}{row.peak&&<span className="session-peak">最高 {formatSpeed(row.peak.speed/10)}</span>}</span>
          {current?<Check/>:<ChevronRight/>}
        </button>
      })}
    </div>
  </section>
}

function CloudMini({table,center,controls,restore,busy,rate,paused,record,source,detail,switcher,bell,
  showTasks,open,updateVersion,styleButton,onOutlines}){
  const {prefs,count,muted,error,weekReset}=center
  const {items,dismiss,bindings}=useAlertBanner(center,bell)
  const notice=miniNotice(items,table.failed)
  const m=table.meter
  const fresh=freshMeter(m,table.time)
  const value=Number.isFinite(m?.used)?Number((100-m.used).toFixed(1))+'%':''
  const period=value?windowName(m.minutes):''
  const quota=table.failed?'等待重连':!value?'暂无额度':!fresh?'上次 '+value:
    (m.minutes===10080?'周余':period.replace(' 小时','h').replace(' 分钟','m'))+' '+value
  const hint=[source,detail,'近 60 秒 '+formatSpeed(rate)+' tok/s',quota].filter(Boolean).join(' · ')
  const Signal=error?CircleAlert:muted?BellOff:Bell
  const label=error?'查看错误':count?'查看 '+count+' 条提醒':'查看提醒与设置'
  return <CloudView {...{rate,record,weekReset,paused,switcher,hint,onOutlines}} showSpeed={showTasks}
    tools={{styleButton,controls,busy,restore:()=>restore(null)}}>
    <div className="cloud-facts">
      <ActivityCount/>
      {notice?<div className="cloud-notice" role="status" {...bindings}>
        <button type="button" title={notice.title+' · '+notice.detail} onClick={open}><span>{notice.title}</span></button>
        <button type="button" aria-label="收起悬浮窗提示" title="收起提示，保留提醒" onClick={dismiss}><X/></button>
      </div>:<span className="cloud-quota" data-long={quota.length>7||undefined}
        data-low={table.failed||quotaLow(m,table.time,prefs)||undefined}
        title={value&&!table.failed?(fresh?'':'上次')+period+'余 '+value:quota}>{quota}</span>}
    </div>
    <button ref={bell} className="cloud-bell" type="button" aria-label={label} title={error||label} onClick={open}>
      <Signal/>{count>0&&<span className="cloud-unread"/>}
    </button>
    <MiniPin center={center} cloud/>
    {!notice&&updateVersion&&<button type="button" className="cloud-update" disabled={busy} onClick={()=>restore('update')}
      title={'查看新版本 '+updateVersion} aria-label={'查看新版本 '+updateVersion}><CircleArrowDown/></button>}
  </CloudView>
}

export function MiniView({table,selectionFromTable,combined,setCombined,paused,center,restore,followFromMini,busy,error,bridge,resize,frame,closeWindow,updateVersion}){
  const [watched,setWatched]=useState(()=>taskIdentity(table.selected))
  const selected=selectionFromTable?table.selected:displayedTask(table.rows,table.allRows,table.selected,watched)
  const name=sessionLabel(selected)??'暂无会话'
  const caption=combined?(table.filtered?'筛选会话':'全部会话'):name
  const scopeText=combined?caption:selected?.project||'跟随选中'
  const action=combined?'切换到单条 · '+name:'切换为合计'
  const raw=combined?table.speeds.total:selected?.rate
  const rate=table.failed||!Number.isFinite(raw)?null:Number(formatSpeed(raw))
  const {pending:items,prefs}=center
  const instrument=prefs.miniSize==='tech'||prefs.miniSize==='dial'
  const [root,compact]=useSmallLayout(prefs.miniSize==='small')
  const small=compact||instrument
  const [panel,setPanel]=useState(null)
  const {outline,drag}=miniHosts(bridge,frame,window.detectiveHost)
  const {bindings,onOutlines,hovered,dragging}=useMiniTools(outline,root,drag)
  const {'data-mini-tools':tools,...events}=bindings
  const lens=prefs.miniSize==='small'
  const cloud=prefs.miniSize==='cloud'
  const styleRef=useRef(null)
  const styleButton=<StyleButton buttonRef={styleRef} open={()=>setPanel('styles')}/>
  const controls=<button type="button" className="mini-close" aria-label="关闭悬浮窗"
    title={frame?'收起到托盘，继续监控':'关闭悬浮窗'} onClick={closeWindow}><X/></button>
  const scope=combined?(table.filtered?'filter':'all'):'task:'+selected?.key
  const task=!combined&&selected?.peak
  const record=useLensRecord((lens||cloud)&&!panel,scope,rate,combined?table.peaks:
    {task:task?.speed,storageError:table.peaks?.singleError})
  const back=useRef(null),bell=useRef(null),switcher=useRef(null),previous=useRef(null)
  const close=()=>setPanel(null)
  function choose(task){
    if(task){
      if(!selectionFromTable) setWatched(taskIdentity(task))
      followFromMini(task)
    }else setCombined(true)
    close()
  }
  useLayoutEffect(()=>{
    const from=previous.current
    previous.current=panel
    if(panel==='inbox') back.current?.focus()
    if(panel||!from)return
    const target=({tasks:switcher,inbox:bell,styles:styleRef})[from].current
    const loading=selectionFromTable&&target?.closest('.lens-art')?.querySelector('.lens-artwork[data-loading]')
    if(!loading){target?.focus();return}
    // Only the lens hides its controls until its artwork is ready.
    const observer=new MutationObserver(()=>{
      if(loading.hasAttribute('data-loading'))return
      observer.disconnect()
      if(target.isConnected&&document.activeElement===document.body)target.focus()
    })
    observer.observe(loading,{attributes:true,attributeFilter:['data-loading']})
    return ()=>observer.disconnect()
  },[panel,selectionFromTable])
  const Scope=combined?Layers:Crosshair
  const overview=!small&&combined&&!table.filtered&&rate!=null
  const status=<MiniStatus {...{table,combined,selected,rate,restore,busy,small}}/>
  const source=[!combined&&selected?.project,caption,peakHint(task)].filter(Boolean).join(' · ')
  const detail=combined?(table.speeds.count?table.speeds.count+' 个可测':table.rows.length?'暂无可测会话':'暂无会话'):
    selected?taskDetail(selected,table.time):'暂无会话'
  return <MiniStage {...{table,bridge,hovered,dragging,panel,resize}} bindings={events} select={choose} following={combined?null:selected?.key}>
  <main data-mini-tools={tools} ref={root} className="mini" data-small={small||undefined} aria-label="悬浮窗" data-still={paused||undefined}
    data-instrument={instrument&&!panel?prefs.miniSize:undefined}
    data-lens={lens&&!panel||undefined} data-cloud={cloud&&!panel||undefined} data-lens-panel={lens&&panel||undefined}
    onKeyDown={e=>{
      if(e.key==='Escape'&&panel&&!e.nativeEvent.isComposing){
        e.preventDefault()
        close()
      }
    }}>
    {panel==='styles'?<StylePicker active={prefs.miniSize} weekReset={center.weekReset} choose={miniSize=>{center.updatePrefs({miniSize});close()}}
      {...{close,controls}}/>:panel==='tasks'?<MiniTasks table={table} following={combined?null:selected?.key} pins={prefs.pins} desktop={center.desktop}
      small={small||lens} {...{choose,close,controls,combined,restore,busy}}/>:panel==='inbox'?<section className="mini-inbox" aria-label="悬浮窗提醒">
      <div className="mini-bar">
        <button ref={back} onClick={close} aria-label="返回速度" title="返回速度"><ArrowLeft/><span>返回速度</span></button>
        <button className="mini-all" disabled={busy} title="全部提醒与设置" aria-label="全部提醒与设置"
          onClick={()=>restore('inbox')}>全部提醒与设置<Maximize2/></button>
        {controls}
      </div>
      <div className="mini-feed">
        {center.error&&<div className="warning" role="alert">{center.error}</div>}
        {items.length?<AlertList items={items} jump={restore} pins={prefs.pins} compact group/>:<p>{table.failed?'已断开，等待重连':'暂无待查看的提醒'}</p>}
      </div>
    </section>:instrument?<InstrumentView {...{table,center,controls,restore,busy,rate,paused,source,detail,
      switcher,bell,updateVersion,styleButton,onOutlines}} pin={<MiniPin center={center} instrument/>}
      showTasks={()=>setPanel('tasks')} open={()=>setPanel('inbox')}/>:cloud?<CloudMini {...{table,center,controls,restore,busy,rate,paused,source,detail,
      record,switcher,bell,updateVersion,styleButton,onOutlines}} showTasks={()=>setPanel('tasks')} open={()=>setPanel('inbox')}/>
      :lens?<LensView {...{table,center,controls,restore,busy,rate,paused,caption,source,detail,
      record,combined,switcher,bell,updateVersion,styleButton,onOutlines}} pin={<MiniPin center={center}/>}
      showTasks={()=>setPanel('tasks')} open={()=>setPanel('inbox')}/>:<>
      <div className="mini-bar" data-overview={overview||undefined}>
        {!small&&<button className="mini-scope-toggle" title={source+' · '+action}
          aria-label={caption+' · '+action}
          onClick={()=>setCombined(!combined,selected)} disabled={combined&&!selected}>
          {overview?<><Activity/>近 60 秒</>:<><Scope/><TaskName name={scopeText}/><ArrowLeftRight/></>}
        </button>}
        {overview&&table.peaks&&<PeakButton mini peaks={table.peaks} disabled={busy} open={()=>restore('peaks')}/>}
        {!small&&!overview&&<span className="mini-grip" title="拖动窗口"><GripHorizontal aria-hidden="true"/></span>}
        {!overview&&<button ref={switcher} className="mini-switch" onClick={()=>setPanel('tasks')} aria-label="换任务"
          aria-description={small?source:undefined} title={small?source+' · 换任务':'换任务'}>
          {small?<><TaskName name={caption}/><ChevronDown/></>:<><List/><span>换任务</span></>}
        </button>}
        {styleButton}
        <button className="restore" title="返回主窗口" aria-label="返回主窗口"
          disabled={busy} onClick={()=>restore(null)}><ArrowLeft/></button>
        {controls}
      </div>
      <div className="mini-reading">
        {!small&&!combined&&selected&&<div className="mini-project" title={name}>
          {prefs.pins.includes(selected.key)&&<Star/>}
          <TaskName name={name}/>
          {task&&<PeakButton mini task={task} disabled={busy} open={()=>restore('peaks')}/>}
        </div>}
        {overview?<button type="button" ref={switcher} className="mini-number" aria-label="换任务"
          data-wide={formatSpeed(rate).length>=6||undefined} aria-description={source+' · '+detail}
          onClick={()=>setPanel('tasks')}><SpeedDigits rate={rate} paused={paused}/><small>tok/s</small></button>:
        <div className="mini-number" title={small?'近 60 秒平均输出速度':undefined} data-wide={formatSpeed(rate).length>=6||undefined}>
          {rate==null?'—':<SpeedDigits rate={rate} paused={paused}/>}
          {small?<span className="mini-units"><small>tok/s</small><ActivityCount/></span>:<small>tok/s</small>}
        </div>}
        {!small&&!overview&&status}
      </div>
      <MiniDial {...{rate,combined,paused}} stale={table.failed} weekReset={center.weekReset}/>
      <MiniFooter {...{table,center,bell,updateVersion,restore,busy,small,status}} open={()=>setPanel('inbox')}/>
    </>}
    {panel&&panel!=='styles'&&center.weekReset&&<WeekSun reset={center.weekReset}/>}
    {error&&<div className="mini-error" role="alert">{error}</div>}
  </main>
  </MiniStage>
}

// The offline example can only move inside its own page. WebView2 handles real windows.
export function MiniPreview(props){
  const ref=useModal()
  const {miniSize,miniTransparency=0}=props.center.prefs
  useLayoutEffect(()=>{
    if(miniSize&&miniSize!=='standard'&&!document.activeElement?.matches('.mini-style'))
      ref.current.focus({preventScroll:true})
  },[miniSize,ref])
  const origin=useRef(null)
  function begin(event){
    if(event.button!==0||!event.isPrimary||event.target.closest('button,input,label')) return
    if(!event.target.closest('.mini-bar,.mini-reading,.mini-dial,.lens,.cloud-window,.instrument-face')) return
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
  return <dialog ref={ref} aria-label="悬浮窗预览" className="mini-preview"
    data-size={miniSize} style={{opacity:(100-miniTransparency)/100}}
    onCancel={event=>{event.preventDefault();props.restore(null)}}
    onPointerDown={begin} onPointerMove={move} onLostPointerCapture={()=>{origin.current=null}}>
    <MiniView {...props} closeWindow={()=>props.restore(null)}/>
  </dialog>
}
