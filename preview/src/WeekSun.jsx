import { useLayoutEffect, useState } from 'react'
import { createPortal } from 'react-dom'
import { Sparkle } from 'lucide-react'
import './week-sun.css'

const disk='./week-sun.webp'
const clouds='./week-cloud.webp'
export const weekSunMs=4200

// Bounds of the seven separate rays in the 440 × 410 transparent image.
// Fade each whole ray in, without a moving cut through the tips.
const rays=[
  [3,202,72,228],[4,100,97,171],[86,39,151,128],[202,3,239,113],
  [284,42,353,130],[338,106,434,172],[358,202,438,229]
].map(([l,t,r,b],i)=>({
  clipPath:'inset('+t/410*100+'% '+(440-r)/440*100+'% '+(410-b)/410*100+'% '+l/440*100+'%)',
  '--lag':450+i*110+'ms'
}))

function Sunrise(){
  return <span className="week-art" aria-hidden="true">
    <span className="week-sky">
      <span className="week-rise">
        <img className="week-disk" src={disk} alt="" draggable="false"/>
        {rays.map((style,i)=><img key={i} className="week-ray" src={disk} style={style} alt="" draggable="false"/>)}
      </span>
    </span>
    <img className="week-bank" src={clouds} alt="" draggable="false"/>
    <Sparkle className="week-star"/><Sparkle className="week-star right"/>
  </span>
}

function SunFrame({reset,paused}){
  // Switching views mid-flight must not rewind the sky or extend its lifetime.
  const [delay]=useState(()=>Math.min(0,reset.started-performance.now()))
  return <div role="status" className="week-sun" data-week={reset.at} data-paused={paused||undefined}
    style={{'--week-delay':delay+'ms','--week-time':weekSunMs+'ms'}}>
    <Sunrise/>
    <span className="week-title">周额度已重置</span>
  </div>
}

export function WeekSun({reset,paused}){
  return <SunFrame key={reset.started} reset={reset} paused={paused}/>
}

// Modal dialogs live above the main page. Keep the same cue visible there
// without opening another dialog or moving keyboard focus.
export function HeaderSun({reset}){
  const [dialog,setDialog]=useState(null)
  useLayoutEffect(()=>{
    const current=()=>setDialog([...document.querySelectorAll('dialog.toolbox[open]')].at(-1)??null)
    current()
    const observer=new MutationObserver(current)
    observer.observe(document.querySelector('main'),{subtree:true,attributeFilter:['open'],childList:true})
    return ()=>observer.disconnect()
  },[])
  const sun=<WeekSun reset={reset}/>
  return dialog?createPortal(sun,dialog):<div className="week-slot">{sun}</div>
}
