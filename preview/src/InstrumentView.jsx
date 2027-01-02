import { useLayoutEffect, useRef } from 'react'
import { ArrowLeft, Bell, BellOff, CircleAlert, CircleArrowDown, X } from 'lucide-react'
import { useAlertBanner } from './Alerts.jsx'
import { ActivityCount } from './MiniActivity.jsx'
import { SpeedDigits } from './MotionUI.jsx'
import { WeekSun } from './WeekSun.jsx'
import { freshMeter, miniNotice, quotaLow } from './alerts.mjs'
import { toolOutlines } from './lens/mask.mjs'
import { windowName } from './quota.mjs'
import { formatSpeed } from './sessions.mjs'
import './instruments.css'

// Measure the fixed targets, never the animated glyphs. As in the illustrated
// widgets the host centers this same aspect ratio at every size and DPI.
function instrumentOutlines(root,dial){
  const canvas=document.createElement('canvas')
  canvas.width=canvas.height=240
  const ctx=canvas.getContext('2d')
  const box=root.getBoundingClientRect()
  const face=root.querySelector('.instrument-face').getBoundingClientRect()
  const x=face.left-box.left,y=face.top-box.top
  ctx.scale(240/box.width,240/box.height)
  ctx.beginPath()
  ctx.roundRect(x,y,face.width,face.height,face.height/2)
  ctx.fill()
  if(!dial&&root.querySelector('.instrument-message')){
    ctx.fillRect(.11*box.width,0,.78*box.width,y+2)
  }
  return toolOutlines(ctx,box,root.querySelectorAll('.instrument-tools button'),()=>{
    // Keep the gaps traversable even when the pointer crosses very slowly.
    if(dial){
      const cx=x+face.width/2,cy=y+face.height/2
      ctx.beginPath()
      ctx.moveTo(cx,cy)
      ctx.arc(cx,cy,box.width*.54,-Math.PI/3,Math.PI/3)
      ctx.fill()
    }else{
      ctx.beginPath()
      ctx.roundRect(x,y,face.width,face.height*1.95,face.height/2)
      ctx.fill()
    }
  })
}

function SpeedBars({rate}){
  const level=rate>0?rate/(rate+25):0
  return <span className="instrument-bars" aria-hidden="true">
    {[4,7,11,15,11,7,4].map((height,i)=><i key={i}
      style={{height:(2+height*level)/18*100+'%',transitionDelay:Math.abs(i-3)*18+'ms'}}/>)}
  </span>
}

function QuotaTicks({value}){
  const lit=Math.round(51*(value??0)/100)
  return <span className="instrument-ticks" aria-hidden="true">
    {Array.from({length:51},(_,i)=><i key={i} data-lit={i<lit||undefined}
      style={{transform:'rotate('+(220.5+i*279/50)+'deg)'}}/>)}
  </span>
}

export function InstrumentView({table,center,controls,restore,busy,rate,paused,source,detail,
  switcher,bell,updateVersion,styleButton,onOutlines,pin,showTasks,open}){
  const {prefs,weekReset,count,error,muted}=center
  const dial=prefs.miniSize==='dial'
  const root=useRef(null)
  const {items,dismiss,bindings}=useAlertBanner(center,bell)
  const notice=miniNotice(items,table.failed)
  const message=!!(notice||weekReset||updateVersion)
  useLayoutEffect(()=>{
    if(!onOutlines)return
    onOutlines(instrumentOutlines(root.current,dial))
    return ()=>onOutlines(null)
  },[onOutlines,dial,message])

  const meter=table.failed?null:table.meter
  const remaining=Number.isFinite(meter?.used)?Number((100-meter.used).toFixed(1)):null
  const fresh=freshMeter(meter,table.time)
  const low=quotaLow(meter,table.time,prefs)
  const period=remaining==null?'':windowName(meter.minutes)
  const label=table.failed?'已断开':remaining==null?'暂无额度':!fresh?'上次':
    period.replace(' 小时','h').replace(' 分钟','m')+'余'
  const quota=remaining==null?'':remaining+'%'
  const quotaHint=quota?(fresh?'':'上次')+period+'余 '+quota+(low?' · 额度偏低':''):label
  const speed=formatSpeed(rate)
  const hint=[source,table.failed?'已断开，等待重连':detail,'近 60 秒 '+speed+' tok/s',quotaHint].filter(Boolean).join(' · ')
  const Signal=error?CircleAlert:muted?BellOff:Bell
  const alerts=error?'查看错误':count?'查看 '+count+' 条提醒':'查看提醒与设置'
  return <section className="instrument-window" ref={root} aria-label={dial?'圆形仪表':'状态条'}>
    <div className="instrument-face">
      {dial?<QuotaTicks value={fresh?remaining:null}/>:<SpeedBars rate={rate}/>}
      <button ref={switcher} type="button" className="instrument-speed" aria-label="换任务"
        title={hint+' · 换任务'} aria-description={hint} onClick={showTasks}>
        <span className="instrument-value" style={{'--digits':Math.max(4,speed.length)}}>
          {rate==null?'—':<SpeedDigits rate={rate} paused={paused}/>}
        </span>
        <small>tok/s</small>
      </button>
      <div className="instrument-facts">
        <ActivityCount/>
        <span className="instrument-quota" title={quotaHint} data-low={low||undefined}
          data-long={label.length+quota.length>6||undefined} data-stale={!fresh||undefined}>
          <span>{label}</span>{quota&&<b>{quota}</b>}
        </span>
      </div>
      {!!count&&<span className="instrument-unread" aria-hidden="true"/>}
    </div>
    {message&&<div className="instrument-message">
      {notice?<div role="status" {...bindings}>
        <button type="button" title={notice.title+' · '+notice.detail} onClick={open}><span>{notice.title}</span></button>
        <button type="button" aria-label="收起悬浮窗提示" title="收起提示，保留提醒" onClick={dismiss}><X/></button>
      </div>:weekReset?<WeekSun reset={weekReset} paused={paused}/>:
        <button type="button" className="instrument-update" title={'查看新版本 '+updateVersion}
          aria-label={'查看新版本 '+updateVersion} disabled={busy} onClick={()=>restore('update')}>
          <CircleArrowDown/>有新版本
        </button>}
    </div>}
    <div className="instrument-tools" role="group" aria-label="悬浮窗控制">
      <button type="button" className="restore" aria-label="返回主窗口" title="返回主窗口"
        disabled={busy} onClick={()=>restore(null)}><ArrowLeft/></button>
      {styleButton}
      <button type="button" ref={bell} className="instrument-bell" aria-label={alerts} title={error||alerts} onClick={open}>
        <Signal/>
      </button>
      {pin}
      {controls}
    </div>
  </section>
}
