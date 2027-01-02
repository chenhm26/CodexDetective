import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { ArrowLeft, Bell, Pin, PinOff, Trophy } from 'lucide-react'
import { useReducedMotion } from '../MotionUI.jsx'
import { WeekSun } from '../WeekSun.jsx'
import { formatSpeed } from '../sessions.mjs'
import { presets, tierFor } from '../motion.mjs'
import { durationMs, poseAt, stillPose } from './motion.mjs'
import { paintCloudActor } from './paint.mjs'
import { cloudOutlines } from './mask.mjs'
import './cloud.css'

async function decode(src){
  const img=new Image()
  img.src=src
  await img.decode()
  return img
}

function Actor({images,cue,replay,paused,still,record,weekReset}){
  const canvas=useRef(null)
  const clock=useRef({})
  useLayoutEffect(()=>{
    const el=canvas.current
    const ctx=el.getContext('2d')
    const duration=durationMs[cue]??0
    const previous=clock.current
    if(previous.cue!==cue||previous.replay!==replay||previous.week!==weekReset||
      (cue===5&&previous.record!==record)){
      // Removing the record label is not another rise to the highest band.
      const land=cue!==5&&cue!=='week'&&(previous.cue===5||previous.cue==='week')&&previous.replay===replay
      const elapsed=weekReset?Math.max(0,performance.now()-weekReset.started):land?duration:0
      clock.current={cue,replay,elapsed,week:weekReset,record}
    }
    const timer=clock.current
    if(still) timer.elapsed=duration
    let frame,last
    function draw(){
      const playing=timer.elapsed<duration
      const pose=playing?poseAt(cue,timer.elapsed):stillPose(cue)
      paintCloudActor(ctx,images,pose)
      el.dataset.pose=pose.face
      el.dataset.moving=String(playing&&!paused)
    }
    function resize(){
      // Downsample the cels before compositing. Shrinking a full-size canvas
      // directly to 159 px loses fine hair and makes the outline shimmer.
      const side=Math.min(848,2*Math.max(1,Math.round(el.getBoundingClientRect().width*devicePixelRatio)))
      if(el.width===side) return
      el.width=el.height=side
      ctx.setTransform(side/848,0,0,side/848,0,0)
      ctx.imageSmoothingQuality='high'
      draw()
    }
    function paint(time){
      if(last!=null) timer.elapsed+=Math.max(0,time-last)
      last=time
      draw()
      if(timer.elapsed<duration&&!paused) frame=requestAnimationFrame(paint)
    }
    const observer=new ResizeObserver(resize)
    observer.observe(el)
    resize()
    paint(performance.now())
    return ()=>{
      observer.disconnect()
      cancelAnimationFrame(frame)
    }
  },[images,cue,replay,paused,still,record,weekReset])
  return <canvas width="848" height="848" ref={canvas} aria-hidden="true"/>
}

function SpeedDigits({speed}){
  const digits=useRef(null)
  useLayoutEffect(()=>{
    const text=digits.current
    const box=text.parentElement
    // Some system fonts have wider tabular digits. Keep the unit and controls fixed.
    function fit(){
      const width=text.offsetWidth
      if(width) text.style.transform='scaleX('+Math.min(1,box.clientWidth/width)+')'
    }
    fit()
    const observer=new ResizeObserver(fit)
    observer.observe(box)
    observer.observe(text)
    return ()=>observer.disconnect()
  },[])
  return <span className="cloud-value" data-wide={speed.length>4||undefined}
    style={{'--length':Math.max(4,speed.length)}}>
    <span ref={digits} className="cloud-digits">{speed}</span>
  </span>
}

export function CloudView({rate,record,weekReset,quota,replay,paused,pinned,togglePin,openBell,showSpeed,onReady,
  tools,onOutlines,switcher,hint,children}){
  const [images,setImages]=useState(null)
  const [error,setError]=useState(false)
  const reduced=useReducedMotion()
  const cloud=useRef(null)
  const root=useRef(null)
  const tier=rate==null?null:tierFor(rate)
  const cue=weekReset?'week':rate==null?null:record?5:tier
  useEffect(()=>{
    let active=true
    // The first frame should contain the entire character, even on a cold start.
    const base=cloud.current
    Promise.all([decode('./cloud-heads.webp'),decode('./cloud-parts.webp'),decode('./cloud-detail.webp'),
      decode('./cloud-collar.webp'),base.decode()])
      .then(([heads,parts,detail,collar])=>{
        if(!active) return
        setImages({heads,parts,detail,collar,base})
        onReady?.(true)
      })
      .catch(err=>{
        if(!active) return
        console.error('云朵悬浮窗插画加载失败',err)
        setError(true)
      })
    return ()=>{active=false}
  },[onReady])
  useLayoutEffect(()=>{
    if(!onOutlines||!images) return
    try {
      onOutlines(cloudOutlines(root.current,images))
    } catch(err){
      console.error('云朵点击轮廓生成失败',err)
    }
    return ()=>onOutlines(null)
  },[onOutlines,images,weekReset])
  const speed=formatSpeed(rate)
  const label=rate==null?'暂无读数':record?'新纪录':presets[tier].name
  return <section ref={root} className="cloud-window" aria-label="云朵悬浮窗" aria-busy={!images&&!error}
    data-tier={tier} data-ready={!!images} data-record={!!record||undefined}>
    {error&&<p role="alert">插画加载失败，请切换风格或重新打开悬浮窗。</p>}
    {tools&&<div className="cloud-tools" role="group" aria-label="悬浮窗控制">
      <button type="button" className="restore" aria-label="返回主窗口" title="返回主窗口"
        disabled={tools.busy} onClick={tools.restore}><ArrowLeft/></button>
      {tools.styleButton}
      {tools.controls}
    </div>}
    {images&&weekReset&&<WeekSun reset={weekReset} paused={paused}/>}
    <div className="cloud-layers">
      <img ref={cloud} src="./cloud-base.webp" draggable="false" alt=""/>
      {images&&<Actor {...{images,cue,replay,paused,record,weekReset}} still={reduced}/>}
    </div>
    {!error&&(images||children)&&<div className="cloud-content">
      {!weekReset&&record&&<div className="cloud-record" role="status"><Trophy/>{record.label}</div>}
      <button ref={switcher} className="cloud-reading" type="button" onClick={showSpeed}
        title={hint?undefined:label+' · 重播动作'} aria-description={hint}
        aria-label={hint?'换任务':label+'，'+speed+' tok/s，重播动作'}>
        <SpeedDigits speed={speed}/>
        <span className="cloud-unit">tok/s</span>
      </button>
      {children??<><span className="cloud-quota" title={quota}>{quota}</span>
      <button className="cloud-bell" type="button" aria-label="查看提醒" title="查看提醒" onClick={openBell}>
        <Bell/>
      </button>
      <button className="cloud-pin" type="button" aria-label="悬浮窗始终置顶" aria-pressed={pinned}
        title={pinned?'取消置顶（模拟）':'置顶（模拟）'} onClick={togglePin}>
        {pinned?<Pin fill="currentColor"/>:<PinOff/>}
      </button></>}
    </div>}
  </section>
}
