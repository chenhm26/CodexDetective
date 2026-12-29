import { elapsed, isRemote, modelIssue, outputAt, sessionLabel, taskDetail, taskIdentity } from './sessions.mjs'
import { windowName } from './quota.mjs'

export const defaults={density:'auto',pins:[],system:false,low:10,stall:5,muteUntil:0,disabled:[]}
export const categories={done:'任务完成',stall:'长时间无输出',diff:'模型名称不同',slow:'持续降速',low:'额度偏低',restored:'额度恢复'}

export const bannerEnabled=(prefs,now)=>prefs.banner!==false&&prefs.muteUntil<=now

// Filter the inbox only. New event detection and the main list use the full feed.
export function filterAlerts(items,query,onlyPins,pins){
  const text=query.trim().toLowerCase()
  if(!text&&!onlyPins) return items
  return items.filter(({session,kind,detail})=>{
    if(onlyPins&&(!session||!pins.includes(session.key))) return false
    return !text||[session?.project,session?.device,session?.name,categories[kind],detail]
      .some(value=>value?.toLowerCase().includes(text))
  })
}

export function alertGroups(events){
  const groups=new Map()
  for(const item of events){
    if(!groups.has(item.kind)) groups.set(item.kind,[])
    groups.get(item.kind).push(item)
  }
  return Array.from(groups,([kind,items])=>{
    if(kind==='stall') items.sort((a,b)=>b.wait-a.wait)
    return {kind,items}
  })
}

export function alertDigest(events){
  const groups=alertGroups(events)
  if(groups.length!==1){
    return {kind:'many',title:events.length+' 条新提醒',
      detail:groups.map(g=>categories[g.kind]+' '+g.items.length+' 条').join(' · ')}
  }
  const [{kind,items}]=groups
  if(items.length===1){
    const {session,detail}=items[0]
    return {kind,title:categories[kind],detail:[session?.project,detail].filter(Boolean).join(' · ')}
  }
  const title=kind==='done'?items.length+' 个任务已完成':categories[kind]+' · '+items.length+' 条'
  const detail=kind==='stall'?'最长等待 '+elapsed(items[0].wait):items[0].detail+' 等 '+items.length+' 条'
  return {kind,title,detail}
}

export function notification(events,prefs,now) {
  if(!prefs.system||prefs.muteUntil>now) return null
  const enabled=events.filter(e=>!prefs.disabled.includes(e.kind))
  return enabled.length>1?'many':enabled[0]?.kind??null
}

const meterID=m=>m.plan+'-'+m.minutes
const remaining=m=>windowName(m.minutes)+'额度剩余 '+Number((100-m.used).toFixed(2))+'%'

export function freshMeter(m,time) {
  return Number.isFinite(m?.used)&&Number.isFinite(m.at)&&!m.expired&&time>=m.at&&time-m.at<=900
}

export function quotaLow(m,time,prefs) {
  return freshMeter(m,time)&&!prefs.disabled.includes('low')&&m.used>=100-prefs.low
}

export function alertStep(previous,data,prefs) {
  const {time,allRows,failed}=data
  const current=[],recent=[]
  const state={current,events:[],recent,time,rows:new Map(),meters:new Map()}
  if(failed||!allRows||!time) return state
  state.ready=true
  const continuous=previous?.ready&&time>=previous.time&&time-previous.time<30
  function add(list,kind,id,detail,row=null){
    if(prefs.disabled.includes(kind)) return
    const session=taskIdentity(row)
    const item={kind,id:kind+'-'+id,detail,session,time}
    if(kind==='stall') item.wait=time-outputAt(row)
    list.push(item)
  }

  // Between expiry and the next report there is no active meter. Keep the last
  // confirmed low for comparison only. A clock-based prediction cannot restore it.
  if(continuous) for(const [id,m] of previous.meters) {
    if(m.identified!==false&&m.used>=100-prefs.low&&time-m.at<m.minutes*60) state.meters.set(id,m)
  }
  for(const m of data.meters??(data.meter?[data.meter]:[])){
    if(!freshMeter(m,time)) continue
    const id=meterID(m),prior=state.meters.get(id)
    state.meters.set(id,m)
    if(quotaLow(m,time,prefs)) add(current,'low',id,remaining(m))
    else if(continuous&&m.used<100-prefs.low&&prior?.used>=100-prefs.low&&m.at>prior.at&&m.since===prior.since&&
        m.identified!==false&&prior.identified!==false) add(recent,'restored',id+'-'+m.at,remaining(m))
  }
  for(const row of allRows){
    const {key,startedAt,endedAt}=row
    const prev=previous?.rows.get(key)
    state.rows.set(key,{startedAt,finished:row.finished})
    if(continuous&&prev?.finished===false&&row.finished&&row.outcome==='complete'&&
        prev.startedAt===startedAt&&endedAt>=previous.time-2&&endedAt<=time+1)
      add(recent,'done',key+'-'+endedAt,sessionLabel(row),row)
    if(!isRemote(row)&&((modelIssue(row.status)&&time-row.at<3600)||
        row.recent?.some(r=>modelIssue(r.status)&&time-r.at<60)))
      add(current,'diff',key,sessionLabel(row),row)
    if(!row.finished&&!row.activity&&(!isRemote(row)||row.minute_tokens!=null)&&
        Number.isFinite(outputAt(row))&&time-outputAt(row)>=prefs.stall*60)
      add(current,'stall',key,sessionLabel(row)+' · '+taskDetail(row,time),row)
  }
  for(const a of data.alerts??[]){
    const detail=[a.model,a.effort,a.length].filter(Boolean).join(' · ')
    add(current,'slow',detail,detail+' tokens')
  }
  if(continuous){
    const seen=new Set(previous.current.map(e=>e.id))
    state.events=recent.concat(current.filter(e=>!seen.has(e.id)&&
      (!e.session||previous.rows.has(e.session.key))))
  }
  return state
}
