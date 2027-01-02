import { useEffect, useEffectEvent, useLayoutEffect, useRef, useState } from 'react'
import { CheckCircle2, Clock3, CircleAlert, CircleHelp } from 'lucide-react'
import { Segments } from './Controls.jsx'
import { formatUSD } from './quota.mjs'
import { cadence, presets, scaleFor, tierFor } from './motion.mjs'
import { performer, prepareEffects } from './performer.mjs'
import { drawGauge, drawTrend, plotIndex, trendScale } from './panel.mjs'
import { clock, count, formatSpeed, isRemote, modelIssue, peakModelText, recentRates, remoteTime, sessionLabel, splitName, taskDetail } from './sessions.mjs'

function image(url) {
  const img = new Image()
  img.src = url
  return img.decode().then(() => img)
}

export const dragonImage='./dragon.png'
let sprites
export function Mascot({rate,combined,paused,stale}) {
  const canvas = useRef(null)
  const [assets,setAssets] = useState(null)
  const [failed, setFailed] = useState(false)
  const phase = useRef(0)
  const drawn = useRef(false)
  const speed=rate??0
  const band=tierFor(speed)
  const frozen=paused||stale
  const scope=combined?'全部会话':'当前会话'
  const reading=rate==null?'暂无速度':formatSpeed(rate)+' tok/s'
  const label='白发龙娘小叽 · '+(stale?'等待更新':paused?'动画已暂停':
    scope+' · '+reading+' · '+presets[band].name)
  useEffect(()=>{
    sprites ??= Promise.all([image('./monitor.png'), image(dragonImage)])
      .then(([monitor,dragon])=>({monitor:prepareEffects(monitor),dragon}))
    sprites.then(setAssets).catch(error=>{console.error(error);setFailed(true)})
  },[])
  useLayoutEffect(()=>{
    // Paint the new speed before the gauge is visible, retaining the current motion phase.
    if(!assets || (frozen && drawn.current)) return
    const ctx=canvas.current.getContext('2d')
    let next,prev
    function tick(now){
      if(!frozen) next=requestAnimationFrame(tick)
      if(prev!=null && now-prev<31) return
      const elapsed=prev==null ? 0 : Math.min((now-prev)/1000,0.09)
      prev=now
      phase.current+=elapsed*cadence(speed)
      ctx.clearRect(0,0,540,490)
      performer(ctx,assets,{speed,band,time:now/1000,phase:phase.current},
        {x:270,floor:474,zoom:1})
      drawn.current=true
    }
    tick(performance.now())
    return ()=>cancelAnimationFrame(next)
  },[assets,speed,band,frozen])
  if(failed) return <span role="alert">角色素材加载失败</span>
  return <div className="stage" role="img" title={label} aria-label={label}>
    <canvas ref={canvas} width="540" height="490" className="mascot" aria-hidden="true"/>
  </div>
}

export function Audit({status}) {
  if(status==='同名')return <CheckCircle2 className="good" aria-label="同名"/>
  if(modelIssue(status))return <CircleAlert className="warning" aria-label={status}/>
  return <Clock3 className="muted" aria-label={status}/>
}

// Canvas pixels don't inherit CSS when Framework7 switches the root appearance.
function useChartAppearance(draw,canvas) {
  const repaint=useEffectEvent(draw)
  useLayoutEffect(()=>{
    const observer=new MutationObserver(()=>repaint())
    observer.observe(document.documentElement,{attributes:true,attributeFilter:['class']})
    const size=canvas && new ResizeObserver(()=>repaint())
    if(size) size.observe(canvas.current)
    return ()=>{ observer.disconnect(); size?.disconnect() }
  },[canvas])
}

function Trend({session,setupGuide}) {
  const chart=useRef(null)
  const [index,setIndex]=useState(-1)
  const calls=(session?.recent??[]).filter(c=>Number.isFinite(c.batch))
  const rates=recentRates(session)
  const high=trendScale(rates)
  const last=rates.length-1
  const active=Math.min(index,last)
  const value=active<0?last:active
  const call=calls[value]
  const missing=!session?.unavailable&&isRemote(session)&&session.minute_tokens==null
  const text=call && (clock(call.at)+' · '+formatSpeed(call.batch)+' tok/s · '+count(call.tokens)+' tokens · '+formatUSD(call.usd))
  useEffect(()=>drawTrend(chart.current,recentRates(session),active),[session,active])
  useChartAppearance(()=>drawTrend(chart.current,rates,active),chart)
  function point(e) {
    const rect=e.currentTarget.getBoundingClientRect()
    setIndex(plotIndex((e.clientX-rect.left)/rect.width,rates.length))
  }
  function move(e) {
    const next={ArrowLeft:value-1,ArrowDown:value-1,ArrowRight:value+1,ArrowUp:value+1,Home:0,End:last}
    if(!(e.key in next)) return
    e.preventDefault()
    setIndex(Math.max(0,Math.min(last,next[e.key])))
  }
  return <div className="trend">
    <span className={active>=0?'reading':''}>{active>=0?text:
      call?'最近 '+rates.length+' 批 · tok/s':session?.unavailable?'暂无速度记录':
        missing?'远程会话 · '+remoteTime(session):'等待速度回报'}</span>
    <div className="chart-body">
      {call && <div className="ticks" aria-hidden="true">
        <span>{high}</span><span>{high/2}</span><span>0</span>
      </div>}
      <div className="plot" tabIndex={call?0:undefined} role={call?'slider':undefined}
        aria-label="逐批查看输出速度" aria-valuemin={call?1:undefined} aria-valuemax={call?rates.length:undefined}
        aria-valuenow={call?value+1:undefined} aria-valuetext={text}
        onPointerMove={point} onPointerDown={point} onPointerLeave={()=>setIndex(-1)}
        onFocus={()=>setIndex(old=>old<0?last:old)} onBlur={()=>setIndex(-1)} onKeyDown={move}>
        <canvas aria-hidden="true" ref={chart}/>
        {missing&&<span className="no-remote-speed">
          近 60 秒暂无输出计数，未计入合计
          {setupGuide&&<button className="guide-link" aria-haspopup="dialog" onClick={setupGuide}>
            <CircleHelp aria-hidden="true"/>如何添加 SSH 连接</button>}
        </span>}
      </div>
    </div>
  </div>
}

export function TaskName({name}){
  const [start,end]=splitName(name)
  return <span className="task-name"><span>{start}</span>{end&&<span>{end}</span>}</span>
}

function Gauge({rate,combined,setCombined,speeds,filtered,dense,selected}) {
  const dial=useRef(null)
  const speed=rate??0
  const label=combined?(speeds?.count??0)+' 个可测会话合计':selected?'选中会话 '+sessionLabel(selected):'暂无选中会话'
  const value=formatSpeed(rate)
  useLayoutEffect(()=>drawGauge(dial.current,speed),[speed])
  useChartAppearance(()=>drawGauge(dial.current,speed))
  return <div className="gauge">
    <div className="dial" role="img" aria-label={label+'，近 60 秒 '+value+' tok/s'}
      title={label+'，近 60 秒输出量 ÷ 60，量程 '+scaleFor(speed)+' tok/s'}>
      <canvas width="760" height="670" ref={dial} aria-hidden="true"/>
      {speed>400 && !dense && <small className="scale">量程 {scaleFor(speed)}</small>}
      <b className={value.length>=6?'wide':value.length>=5?'compact':''}>
        {Array.from(value,(digit,i)=><i key={(value.length-i)+'-'+digit}>{digit}</i>)}
      </b>
      <span>tok/s</span>
      <small>{combined?(filtered?'筛选 ':'')+(speeds?.count??0)+' 个合计 · 60 秒':'选中 · 60 秒'}</small>
    </div>
    <Segments label="仪表范围" className="speed-scope" value={combined} onChange={value=>setCombined(value)}
      options={[[true,'全部会话','合计当前范围内本机和远程可测会话近 60 秒的速度'],[false,'跟随选中','只显示下方选中的会话']]}/>
  </div>
}

export function Instrument({speeds,selected:s,paused,stale,combined,setCombined,captureText,captureGuide,time,filtered,dense,
  speedHelp,showHelp}){
  const raw=stale?null:combined?speeds?.total:s?.rate
  const rate=Number.isFinite(raw)?Number(formatSpeed(raw)):null
  const detail=s&&(stale?'实时读数已暂停':taskDetail(s,time)+
    (s.finished&&s.endedAt!=null?' · '+clock(s.endedAt):'')+(speedHelp?' · '+speedHelp.label:''))
  return <section className="instrument" aria-label="实时速度">
    <Gauge {...{rate,combined,setCombined,speeds,filtered,dense}} selected={s}/>
    <div className="current" role="region" aria-label="选中会话">
      <div className="current-heading">
        <h2 title={sessionLabel(s)} aria-label={sessionLabel(s)}>{isRemote(s)&&<span className="device-mark">{s.device}</span>}<TaskName name={s?.name??'暂无会话'}/></h2>
        {s&&<div className="now-detail">
          <strong>{s.finished?'近 60 秒':'当前'} {stale?'—':formatSpeed(s.rate)} tok/s</strong>
          {s.peak&&<span className="selected-peak" title={'纪录模型 · '+peakModelText(s.peak.model)}>
            <span>最高 {formatSpeed(s.peak.speed/10)} tok/s</span> · {peakModelText(s.peak.model,true)}
          </span>}
          <span title={detail}>{detail}</span>
        </div>}
      </div>
      {stale?<div className="trend"><span>等待新的速度数据</span></div>:
        <Trend session={s} key={s?.key} setupGuide={speedHelp?.setup?showHelp:null}/>}
      <div className="model-row"><span>请求模型</span><b title={s?.requested}>{s?.requested??'—'}</b></div>
      <div className={'model-row verdict-row'+(modelIssue(s?.status)?' mismatch':'')} title={s?.source}
        key={s?.key+'-'+s?.status}>
        <span>回包模型</span><b title={s?.reported}>{s?.reported??'—'}</b>
        {captureGuide && ['未采集','未返回模型'].includes(s?.reported)
          ? <button className="guide-link" aria-label={captureText} onClick={captureGuide}><CircleHelp/>{captureText}</button>
          : s&&<Audit status={s.status}/>}
      </div>
    </div>
    <Mascot {...{rate,combined,paused,stale}}/>
  </section>
}
