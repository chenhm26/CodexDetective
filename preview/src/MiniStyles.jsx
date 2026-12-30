import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { ArrowLeft, AudioLines, Check, CircleGauge, Cloud, Gauge, Palette, Search } from 'lucide-react'
import { WeekSun } from './WeekSun.jsx'

export const miniStyles=[['standard','仪表盘'],['small','放大镜'],['cloud','云朵'],['tech','状态条'],['dial','圆形仪表']]
const icons={standard:Gauge,small:Search,cloud:Cloud,tech:AudioLines,dial:CircleGauge}

export function useMiniTools(bridge,detached=false){
  const [inside,setInside]=useState(false)
  const [native,setNative]=useState(false)
  const [keyboard,setKeyboard]=useState(false)
  const [touch,setTouch]=useState(()=>matchMedia('(hover: none)').matches)
  const [leaving,setLeaving]=useState(false)
  useEffect(()=>{
    const media=matchMedia('(hover: none)')
    const change=()=>setTouch(media.matches)
    // Native drag regions can receive the pointer before the web content does.
    function receive({data}){
      if(typeof data?.miniHover!=='boolean') return
      setNative(data.miniHover)
      if(!data.miniHover) setInside(false)
    }
    media.addEventListener('change',change)
    bridge?.addEventListener('message',receive)
    return ()=>{
      media.removeEventListener('change',change)
      bridge?.removeEventListener('message',receive)
    }
  },[bridge])
  const shown=inside||native||keyboard||touch
  useEffect(()=>{
    if(!bridge) return
    // Keep the native bridge to the buttons until the exit transition ends.
    if(shown||matchMedia('(prefers-reduced-motion: reduce)').matches){
      setLeaving(shown)
      return
    }
    const timer=setTimeout(()=>setLeaving(false),detached?400:200)
    return ()=>clearTimeout(timer)
  },[bridge,shown,detached])
  return {includeTools:shown||leaving,bindings:{
    'data-mini-tools':shown?'shown':'idle',
    onPointerEnter:()=>setInside(true),
    // A window restored under the cursor may get a move without an enter event.
    onPointerMoveCapture:inside?undefined:()=>setInside(true),
    onPointerLeave:()=>setInside(false),
    onPointerDownCapture:()=>setKeyboard(false),
    onFocus:event=>setKeyboard(event.target.matches(':is(.mini-style,.restore,.mini-close,.instrument-window button):focus-visible')),
    onBlur:()=>setKeyboard(false)
  }}
}

export function useMiniOutline(bridge,includeTools,outlines){
  useLayoutEffect(()=>{
    if(!bridge||!outlines) return
    const mask=includeTools?outlines.shown:outlines.idle
    bridge.postMessage({id:3,action:'window.outline',mask})
  },[bridge,includeTools,outlines])
  // Only restore the rectangular window when leaving this style.
  useLayoutEffect(()=>()=>bridge?.postMessage({id:3,action:'window.outline',mask:''}),[bridge])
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
