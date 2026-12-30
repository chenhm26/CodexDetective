import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { Gauge } from 'framework7-react'
import { ArrowLeft, Bell, BellOff, ChevronDown, Circle, CircleAlert, CircleArrowDown, Crown,
  Sparkle, Star, Trophy, X } from 'lucide-react'
import { dragonImage, TaskName } from './Instrument.jsx'
import { SpeedDigits, useReducedMotion } from './MotionUI.jsx'
import { useAlertBanner } from './Alerts.jsx'
import { WeekSun } from './WeekSun.jsx'
import { miniNotice, freshMeter, quotaLow } from './alerts.mjs'
import { formatSpeed } from './sessions.mjs'
import { windowName } from './quota.mjs'
import { actorFrame, createRecordWatcher, faceOffsets, gestureFrames, lensCue, lensMotion } from './lens.mjs'
import { lensOutlines } from './lens/mask.mjs'
import { useMiniOutline } from './MiniStyles.jsx'
import './lens.css'

export function useLensRecord(active,scope,rate,peaks){
  const [watch]=useState(createRecordWatcher)
  const [record,setRecord]=useState(null)
  useEffect(()=>{
    const reset=()=>{
      watch(scope,null)
      setRecord(null)
    }
    document.addEventListener('visibilitychange',reset)
    return ()=>document.removeEventListener('visibilitychange',reset)
  },[scope,watch])
  useEffect(()=>{
    const current=active&&!document.hidden?rate:null
    const label=watch(scope,current,peaks)
    if(label) setRecord({scope,rate,label})
    else if(current==null) setRecord(null)
    else setRecord(old=>old?.scope===scope?old:null)
  },[active,scope,rate,peaks,watch])
  useEffect(()=>{
    if(!record) return
    const timer=setTimeout(()=>setRecord(null),2200)
    return ()=>clearTimeout(timer)
  },[record])
  return record?.scope===scope&&rate!=null?record:null
}

function useGesture(tier,record,paused,weekReset){
  const previous=useRef(null)
  const [action,setAction]=useState(null)
  const [pose,setPose]=useState(null)
  // Score changes can restart a celebration, ordinary speed samples cannot.
  const week=record?null:weekReset
  const band=record||week?5:tier
  useLayoutEffect(()=>{
    const last=previous.current
    if(last?.band===band&&last.record===record&&last.paused===paused&&last.week===week) return
    previous.current={band,record,paused,week}
    if(week){
      setAction(paused||document.hidden?null:gestureFrames('week',performance.now()-week.started))
      return
    }
    const cue=lensCue(last?.band,band,!!record&&record!==last?.record,paused||document.hidden)
    setAction(cue?gestureFrames(cue):null)
  },[band,record,paused,week])
  useLayoutEffect(()=>{
    if(!action){
      setPose(null)
      return
    }
    const timers=action.map(({at,pose})=>setTimeout(()=>setPose(pose),at))
    function stop(){
      timers.forEach(clearTimeout)
      setPose(null)
    }
    document.addEventListener('visibilitychange',stop)
    return ()=>{
      timers.forEach(clearTimeout)
      document.removeEventListener('visibilitychange',stop)
    }
  },[action])
  return paused?null:pose
}

function LensActor({pose,name,record}){
  const {x,y,w,h,left,top,width}=actorFrame(pose)
  return <span className={pose?'lens-actor':undefined} data-pose={pose?pose.row+'-'+pose.col:undefined}
    style={{left:left+'%',width:width+'%',top:top+'cqw',aspectRatio:w+'/'+h}}>
    <img src={dragonImage} alt={'小叽 · '+name} draggable="false" decoding="sync"
      style={{width:1122/w*100+'%',left:-x/w*100+'%',top:-y/h*100+'%'}}/>
    {pose&&record&&<Crown className="lens-crown" aria-hidden="true"/>}
  </span>
}

function LensMeter({remaining,tier,record,seconds,paused,acting}){
  const orbit=useRef(null)
  // Preserve the light's position when a new speed arrives mid-revolution.
  useLayoutEffect(()=>{
    const spin=orbit.current?.getAnimations()[0]
    if(spin) spin.updatePlaybackRate(3/seconds)
  },[seconds,record,paused])
  return <div className="lens-meter">
    <Gauge size={120} borderWidth={5.5} value={(remaining??0)/100}
      borderColor={remaining?'var(--beam)':'transparent'} borderBgColor="#ffffff42"
      role={remaining==null?undefined:'meter'} aria-hidden={remaining==null}
      aria-label="套餐余量" aria-valuenow={remaining??undefined} aria-valuemin={0} aria-valuemax={100}/>
    {tier>0&&!record&&!paused&&<span ref={orbit} className="lens-orbit" aria-hidden="true">
      {tier===1?<Circle fill="currentColor"/>:<Sparkle fill="currentColor"/>}
      {tier>=3&&<Sparkle fill="currentColor"/>}
      {tier===4&&<Star fill="currentColor"/>}
    </span>}
    {acting&&<div key={'pulse-'+(record?.rate??tier)} className="lens-pulse" aria-hidden="true"/>}
    {record&&!paused&&<div key={record.rate} className="lens-burst" aria-hidden="true">
      {Array.from({length:20},(_,i)=><span key={i} style={{
        '--angle':(i%10)*36+(i>=10?18:0)+'deg',
        '--delay':(i>=10?940:75)+i%3*55+'ms'}}>
        <Sparkle fill="currentColor"/>
      </span>)}
    </div>}
  </div>
}

function LensArtwork({remaining,rate,record,paused,motion,bridge,weekReset,includeTools}){
  const root=useRef(null)
  const [ready,setReady]=useState(false)
  const [outlines,setOutlines]=useState(null)
  // Keep both poses mounted. A cold start or a landing must not expose a
  // half-painted lens while the WebView is decoding the other sheet.
  useLayoutEffect(()=>{
    let active=true
    const art=root.current.parentElement
    const images=[...art.querySelectorAll('img')]
    Promise.all(images.map(image=>image.decode()))
      .then(()=>{
        if(active&&bridge) setOutlines(lensOutlines(art))
      })
      .catch(error=>{if(active) console.error('放大镜图层或轮廓加载失败',error)})
      .finally(()=>{if(active) setReady(true)})
    return ()=>{active=false}
  },[bridge])
  useMiniOutline(bridge,includeTools,outlines)
  const {tier,name,seconds}=motion
  const still=useReducedMotion()||paused
  const pose=useGesture(!ready||rate==null?null:tier,ready?record:null,still,ready?weekReset:null)
  const face=record?5:tier
  const label=record?'庆祝':name
  return <div className="lens-artwork" ref={root} data-loading={!ready||undefined}>
    <img className="lens-frame" draggable="false" alt="" src="./lens-frame.webp" decoding="sync"/>
    <div className="lens-pop" hidden={!pose}><LensActor {...{pose,record}} name={label}/></div>
    <LensMeter {...{remaining,tier,record,seconds}} paused={still} acting={!!pose}/>
    <span className="lens-mascot" hidden={!!pose}>
      <img draggable="false" alt={'小叽 · '+label} src="./lens-expressions.webp" decoding="sync"
        style={{left:-faceOffsets[face%3]+'%',top:face<3?'0':'-100%'}}/>
    </span>
  </div>
}

export function LensView({table,center,controls,restore,busy,rate,paused,caption,source,detail,
  record,combined,switcher,bell,showTasks,open,updateVersion,pin,styleButton,includeTools,frame}){
  const {prefs,count,muted,error,weekReset}=center
  const {items,dismiss,bindings}=useAlertBanner(center,bell)
  const notice=miniNotice(items,table.failed)
  const motion=lensMotion(rate)
  const {tier,name}=motion
  const meter=table.failed?null:table.meter
  const fresh=freshMeter(meter,table.time)
  const remaining=Number.isFinite(meter?.used)?Number((100-meter.used).toFixed(1)):null
  const low=quotaLow(meter,table.time,prefs)
  const quota=remaining==null?null:(fresh?windowName(meter.minutes)+'余':'上次')+' '+remaining+'%'
  const value=formatSpeed(rate)
  const Signal=error?CircleAlert:muted?BellOff:Bell
  const status=table.failed?'等待重连':rate==null?detail:quota||detail
  const hint=[source,detail,name,'近 60 秒 '+value+' tok/s',quota].filter(Boolean).join(' · ')
  return <div className="lens" title={hint}>
    <div className="lens-art" data-tier={tier} data-record={!!record||undefined} data-low={low||undefined}
      data-stale={table.failed||undefined} data-week={weekReset?notice?'notice':'sun':undefined}>
      <LensArtwork remaining={fresh?remaining:null} bridge={frame}
        {...{rate,record,paused,motion,weekReset,includeTools}}/>
      <button type="button" ref={switcher} className="lens-readout" aria-label="换任务"
        aria-description={hint} title={hint+' · 换任务'} onClick={showTasks}>
        <span className="lens-caption" data-visible={!combined||table.filtered||undefined}>
          <TaskName name={caption}/><ChevronDown/>
        </span>
        <span className="lens-value" style={{'--digits':Math.max(4,value.length)}}>
          {rate==null?'—':<SpeedDigits rate={rate} paused={paused}/>}
        </span>
        <span className="lens-unit">tok/s</span>
      </button>
      {weekReset&&<WeekSun reset={weekReset}/>}
      {record&&<div className="lens-record" key={record.rate} role="status"
        aria-label={record.label+' '+formatSpeed(record.rate)+' tok/s'}>
        <Trophy/>{record.label}{rate!==record.rate&&' '+formatSpeed(record.rate)}
      </div>}
      <div className="lens-info" {...bindings}>
        {notice?<div className="lens-notice" role="status">
          <button onClick={open} title={notice.title+' · '+notice.detail} aria-label={notice.title}>
            <span>{notice.kind==='account'?'账户风险':notice.title}</span>
          </button>
          <button aria-label="收起悬浮窗提示" onClick={dismiss}><X/></button>
        </div>:<span title={status}>{status}</span>}
      </div>
      <button type="button" ref={bell} className="lens-bell" onClick={open}
        aria-label={error?'查看错误':count?'查看 '+count+' 条提醒':'查看提醒与设置'}
        title={error||(count?count+' 条提醒':muted?'已静音':'查看提醒与设置')}>
        <Signal/>{count>0&&<Circle className="lens-unread" fill="currentColor"/>}
      </button>
      {pin}
      <div className="lens-tools" role="group" aria-label="悬浮窗控制">
        {styleButton}
        <button className="restore" aria-label="返回主窗口" title="返回主窗口" disabled={busy} onClick={()=>restore(null)}><ArrowLeft/></button>
        {controls}
      </div>
      {updateVersion&&<button className="lens-version" disabled={busy} onClick={()=>restore('update')}
        title={'查看新版本 '+updateVersion} aria-label={'查看新版本 '+updateVersion}><CircleArrowDown/></button>}
    </div>
  </div>
}
