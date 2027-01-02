import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { linuxMiniDrag, miniPointerVisit, miniToolsState } from './desktop.mjs'
import { ArrowLeft, AudioLines, Check, CircleGauge, Cloud, Gauge, Palette, Search } from 'lucide-react'
import { WeekSun } from './WeekSun.jsx'

export const miniStyles=[['standard','仪表盘'],['small','放大镜'],['cloud','云朵'],['tech','状态条'],['dial','圆形仪表']]
const icons={standard:Gauge,small:Search,cloud:Cloud,tech:AudioLines,dial:CircleGauge}

export function useMiniTools(bridge,root,dragHost=bridge){
  const [inside,setInside]=useState(false)
  const pointer=useMemo(()=>miniPointerVisit(setInside),[])
  const [native,setNative]=useState(false)
  const [crossing,setCrossing]=useState(false)
  const [dragTools,setDragTools]=useState(null)
  const [keyboard,setKeyboard]=useState(false)
  const [touch,setTouch]=useState(()=>matchMedia('(hover: none)').matches)
  const [outlines,setOutlines]=useState(null)
  const drag=useMemo(()=>bridge?.platform==='linux'?linuxMiniDrag(
    active=>setDragTools(active?root.current?.dataset.miniTools==='shown':null),
    ()=>bridge.postMessage({id:3,action:'window.drag'})
  ):null,[bridge,root])
  useEffect(()=>{
    const media=matchMedia('(hover: none)')
    const change=()=>setTouch(media.matches)
    // Native drag regions can receive the pointer before the web content does.
    function receive({data}){
      if(bridge?.platform==='linux'&&typeof data?.miniVisible==='boolean'){
        pointer.show(data.miniVisible)
        if(data.miniVisible)return
        setNative(false)
        setCrossing(false)
        setDragTools(null)
        setKeyboard(false)
        return
      }
      if(typeof data?.miniDragging==='boolean')
        setDragTools(data.miniDragging?root.current?.dataset.miniTools==='shown':null)
      if(typeof data?.miniHover!=='boolean') return
      setNative(data.miniHover)
      if(!data.miniHover) setInside(false)
    }
    media.addEventListener('change',change)
    dragHost?.addEventListener('message',receive)
    return ()=>{
      media.removeEventListener('change',change)
      dragHost?.removeEventListener('message',receive)
    }
  },[bridge,dragHost,root,pointer])
  const hovered=inside||native
  useEffect(()=>{
    if(!bridge||!outlines){setCrossing(false);return}
    if(hovered){setCrossing(true);return}
    // Keep the actual hit targets enabled during a short leave/re-entry,
    // including the leave sent by WebView2 when the host changes bounds.
    const timer=setTimeout(()=>setCrossing(false),150)
    return ()=>clearTimeout(timer)
  },[bridge,hovered,outlines])
  const requested=dragTools??(hovered||crossing||keyboard||touch)
  const ready=useMiniOutline(bridge,root,outlines,requested)
  return {hovered,dragging:dragTools!==null,onOutlines:bridge?setOutlines:null,bindings:{
    ...drag,
    'data-mini-tools':miniToolsState(requested,ready,bridge?.platform,document.documentElement.dataset.miniSurface),
    onPointerEnter:pointer.enter,
    // A window restored under the cursor may get a move without an enter event.
    onPointerMoveCapture:inside?undefined:pointer.enter,
    onPointerLeave:()=>setInside(false),
    onPointerDownCapture:()=>setKeyboard(false),
    onFocus:event=>setKeyboard(event.target.matches(':is(.mini-style,.restore,.mini-close,.instrument-window button,.activity-row):focus-visible')),
    onBlur:()=>setKeyboard(false)
  }}
}

let outlineId=0
function useMiniOutline(bridge,root,outlines,requested){
  const [ready,setReady]=useState(true)
  const expanded=useRef(false)
  const shaped=!!outlines
  useLayoutEffect(()=>{
    if(!shaped) return
    return ()=>bridge.postMessage({id:++outlineId,action:'window.outline',mask:''})
  },[bridge,shaped])
  useLayoutEffect(()=>{
    if(!outlines){
      expanded.current=false
      setReady(true)
      return
    }
    const id=++outlineId
    const apply=mask=>bridge.postMessage({id,action:'window.outline',mask})
    if(requested){
      // Posting a message does not mean Windows has expanded the previous region yet.
      function receive({data}){
        if(data?.miniOutline===id) setReady(true)
      }
      bridge.addEventListener('message',receive)
      expanded.current=true
      apply(outlines.shown)
      return ()=>bridge.removeEventListener('message',receive)
    }
    // Keep the buttons inside the region through the last visible frame. Only
    // wait for their opacity, never for the continuously animated dial or mascot.
    const buttons=[...root.current.querySelectorAll('.lens-tools button,.cloud-tools button,.instrument-tools button')]
    // A quick exit and re-entry may happen before the first frame is painted.
    // Preserve the short pointer crossing interval even when no fade has started.
    const grace=expanded.current&&!matchMedia('(prefers-reduced-motion: reduce)').matches
    const earliest=performance.now()+(grace?75:0)
    let frame
    function shrink(){
      if(performance.now()<earliest||buttons.some(button=>Number(getComputedStyle(button).opacity)>0)){
        frame=requestAnimationFrame(shrink)
        return
      }
      expanded.current=false
      setReady(false)
      apply(outlines.idle)
    }
    shrink()
    return ()=>cancelAnimationFrame(frame)
  },[bridge,root,outlines,requested])
  return ready
}

export function StyleButton({buttonRef,open}){
  return <button ref={buttonRef} className="mini-style" type="button" aria-label="切换风格" title="切换风格" onClick={open}>
    <Palette aria-hidden="true"/>
  </button>
}

export function StylePicker({active='standard',choose,close,controls,weekReset}){
  const selected=useRef(null)
  useLayoutEffect(()=>{selected.current?.focus({preventScroll:true})},[])
  return <section className="mini-inbox mini-styles" aria-label="悬浮窗风格">
    <div className="mini-bar">
      <button type="button" onClick={close} aria-label="返回速度" title="返回速度"><ArrowLeft/></button>
      {weekReset?<WeekSun reset={weekReset}/>:<strong>切换风格</strong>}
      {controls}
    </div>
    <div className="style-options">
      {miniStyles.map(([id,label])=>{
        const Icon=icons[id],current=active===id
        return <button type="button" key={id} ref={current?selected:null} aria-pressed={current}
          onClick={()=>current?close():choose(id)}>
          <Icon aria-hidden="true"/>{label}{current&&<Check aria-hidden="true"/>}
        </button>
      })}
    </div>
  </section>
}
