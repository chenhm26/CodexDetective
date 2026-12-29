import { Fragment, useEffect, useState } from 'react'
import NumberFlow from '@number-flow/react'
import './motion.css'
import { Activity, ChartColumn, List, CircleAlert, Wallet, Wrench } from 'lucide-react'

const icons=[Activity,List,ChartColumn,CircleAlert,Wallet]
const timing={duration:245,easing:'cubic-bezier(.2,.72,.23,1)'}
const format={minimumFractionDigits:1,maximumFractionDigits:1,useGrouping:false}

export function useReducedMotion() {
  const [reduced,setReduced]=useState(()=>matchMedia('(prefers-reduced-motion: reduce)').matches)
  useEffect(()=>{
    const media=matchMedia('(prefers-reduced-motion: reduce)')
    const sync=()=>setReduced(media.matches)
    media.addEventListener('change',sync)
    return ()=>media.removeEventListener('change',sync)
  },[])
  return reduced
}

export function SpeedDigits({rate,paused}) {
  return <><span className="spoken-speed">{rate.toFixed(1)}</span>
    <NumberFlow value={rate} locales="en-US" format={format} animated={!paused}
      transformTiming={timing} spinTiming={timing} opacityTiming={{duration:135}} aria-hidden="true"/></>
}

export function Navigation({tabs,tab,setTab,children,attention}) {
  return <nav aria-label="监控页面">
    {[[0,1,3],[2,4]].map((group,index)=><Fragment key={index}>
      <span className="nav-caption">{index?'用量与分析':'会话监控'}</span>
      {group.map(i=>{
        const Icon=icons[i]
        return <button key={i} aria-label={tabs[i]} aria-current={tab===i?'page':undefined} onClick={()=>setTab(i)}>
          <Icon aria-hidden="true"/><span>{tabs[i]}</span>
        </button>
      })}
    </Fragment>)}
    {tabs[5]&&<>
      <span className="nav-caption">诊断与修复</span>
      <button className="issues-link" aria-label={tabs[5]} aria-current={tab===5?'page':undefined}
        aria-description={attention?'Windows 账户有登录风险':undefined} onClick={()=>setTab(5)}>
        <Wrench aria-hidden="true"/><span>{tabs[5]}</span>{attention&&<b aria-hidden="true">!</b>}
      </button>
    </>}
    <div className="sidebar-bottom">{children}</div>
  </nav>
}
