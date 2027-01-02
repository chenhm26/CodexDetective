import { elapsed, isRemote, matchesSearch, modelIssue, outputAt, sessionLabel, taskDetail, taskIdentity } from './sessions.mjs'
import { windowName } from './quota.mjs'

export const defaults={density:'auto',pins:[],pinnedOnly:false,system:false,low:10,stall:5,muteUntil:0,disabled:[]}
export const categories={diagnostic:'本机诊断',done:'任务完成',stall:'长时间无输出',compact:'频繁压缩',diff:'模型名称不同',slow:'持续降速',low:'额度偏低',restored:'额度恢复',account:'Windows 账户风险',disk:'磁盘空间持续减少',config:'配置保护异常'}

export const deviceKinds=['account','disk','config','diagnostic']
export const problemNames={account:'账户风险',disk:'磁盘空间',config:'配置文件',compact:'任务反复整理上下文',
  network:'连接与重试',history:'会话记录',git:'后台资源占用',mcp:'外部工具异常',sandbox:'Windows 沙箱',
  encoding:'中文乱码保护',rules:'Codex 规则检查',trees:'项目副本异常'}

export function findingText(topic,item){
  if(!item||item.unavailable)return item?.summary
  if(topic==='mcp')return item.risk?'后台进程较多，来源待确认':item.pending?'等待复查':'未见异常'
  if(topic==='trees')return item.risk?'路径待核对':'未见异常'
  if(topic==='rules'&&!item.risk&&item.summary?.startsWith('AGENTS.'))return '已找到全局规则'
  return item.summary
}

export function storageSize(value){
  if(!Number.isFinite(value))return '—'
  const units=['B','KiB','MiB','GiB','TiB']
  let n=value,index=0
  while(Math.abs(n)>=1024&&index<units.length-1){n/=1024;index++}
  return Number(n.toFixed(1))+' '+units[index]
}

export function healthAlerts({disk,config,checks},prefs){
  const result=[]
  if(!prefs.disabled.includes('disk')){
    for(const row of disk?.rows??[]){
      if(row.risk)result.push({kind:'disk',id:'disk-'+row.key,
        detail:row.label+' 增加 '+storageSize(row.growth)+'，磁盘剩余 '+storageSize(row.free)})
    }
  }
  const monitorConfig=config?.enabled||checks?.at&&!prefs.disabled.includes('diagnostic')
  const configFailed=monitorConfig&&(config?.state==='unavailable'||(config?.settled&&config.state==='invalid'))
  if(!prefs.disabled.includes('config')&&(config?.error||configFailed)){
    result.push({kind:'config',id:'config',detail:config.error||config.message})
  }
  if(!prefs.disabled.includes('diagnostic')){
    for(const [topic,item] of Object.entries(checks?.items??{})){
      if(item.risk&&Object.hasOwn(problemNames,topic)){
        const label=topic==='mcp'?'':problemNames[topic]+' · '
        result.push({kind:'diagnostic',id:'diagnostic-'+topic,topic,detail:label+findingText(topic,item)})
      }
    }
  }
  return result
}

// The native account sampler runs independently of the session feed, even when no task is active.
export function accountStep(previous,sample){
  const {state,failures,locked,threshold,browser}=sample
  const local=state==='local'&&typeof locked==='boolean'
  const known=Number.isInteger(failures)&&failures>=0
  const prior=previous?.level??0
  if(!local||(!locked&&!known)){
    const item=prior?{kind:'account',id:'account',detail:'之前有登录风险，当前状态无法确认'}:null
    return {state:state==='unsupported'?state:'unknown',item,notify:false,level:prior}
  }
  const limit=Number.isInteger(threshold)&&threshold>0
  const near=limit&&threshold-failures<=2
  const level=locked?3:failures===0?0:near?2:1
  const count=known?'验证失败 '+failures+(limit?' / '+threshold:'')+' 次':'失败次数未知'
  const message=locked?'账户已锁定':limit&&failures>=threshold?'已达锁定阈值':level===2?'接近锁定阈值':'请暂停浏览器测试'
  const left=!locked&&limit&&threshold>failures?'还差 '+(threshold-failures)+' 次':''
  const detail=[browser,locked&&message,count,left,!locked&&message].filter(Boolean).join(' · ')
  const item=level?{kind:'account',id:'account',detail}:null
  return {...sample,level,item,notify:level>prior}
}

export const bannerEnabled=(prefs,now)=>prefs.banner!==false&&prefs.muteUntil<=now

// Filter the inbox only. New event detection and the main list use the full feed.
export function filterAlerts(items,query,onlyPins,pins){
  if(!query.trim()&&!onlyPins) return items
  const matches=matchesSearch(query)
  return items.filter(({session,kind,detail})=>{
    if(onlyPins&&(!session||!pins.includes(session.key))) return false
    return matches(session?.project,session?.device,session?.name,categories[kind],detail)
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

// Filter before grouping. Quota, aggregate speed and device risks do not belong to a task.
export function popupEvents(events,prefs) {
  return events.filter(e=>!prefs.disabled.includes(e.kind)&&
    (!prefs.pinnedOnly||!e.session||prefs.pins.includes(e.session.key)))
}

export function notification(events,prefs,now) {
  if(!prefs.system||prefs.muteUntil>now) return null
  const enabled=popupEvents(events,prefs)
  return enabled.length>1?'many':enabled[0]?.kind??null
}

export function miniNotice(items,failed){
  const visible=failed?items.filter(e=>deviceKinds.includes(e.kind)):items
  return visible.length?alertDigest(visible):null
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
  // Start at the first live sample. The previous meter may expire before the
  // new week is observed, and rebuilding history can deliver a report late.
  state.weekSeen=continuous?previous.weekSeen:time
  function add(list,kind,id,detail,row=null){
    if(prefs.disabled.includes(kind)) return
    const session=taskIdentity(row)
    const item={kind,id:kind+'-'+id,detail,session,time}
    if(kind==='stall') item.wait=time-outputAt(row)
    list.push(item)
    return item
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
    const confirmed=m.weekConfirmedAt
    if(m.minutes===10080&&m.identified===true&&Number.isFinite(confirmed)&&
        confirmed>state.weekSeen&&confirmed<=m.at){
      state.weekSeen=confirmed
      if(!prefs.disabled.includes('restored')) state.weekReset=confirmed
    }
    if(quotaLow(m,time,prefs)) add(current,'low',id,remaining(m))
    else if(continuous&&m.used<100-prefs.low&&prior?.used>=100-prefs.low&&m.at>prior.at&&m.since===prior.since&&
        m.identified!==false&&prior.identified!==false){
      const item=add(recent,'restored',id+'-'+m.at,remaining(m))
      if(item&&state.weekReset&&m.minutes===10080) item.weekReset=true
    }
  }
  for(const row of allRows){
    const {key,startedAt,endedAt}=row
    const prev=previous?.rows.get(key)
    const seenCompact=prev?.startedAt===startedAt&&prev?.seenCompact
    const compact=!row.finished&&!isRemote(row)&&row.compaction
    state.rows.set(key,{startedAt,finished:row.finished,seenCompact:!!(seenCompact||compact)})
    if(compact){
      const detail=sessionLabel(row)+' · 10 分钟内'+(compact.auto?'自动':'')+'压缩 '+compact.count+' 次，用量仍在增加'
      const id=key+'-'+startedAt
      add(current,'compact',id,detail,row)
    }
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
    const detail=[a.custom&&'自定义渠道',a.model,a.effort,a.length].filter(Boolean).join(' · ')
    add(current,'slow',detail,detail+' tokens')
  }
  if(continuous){
    const seen=new Set(previous.current.map(e=>e.id))
    state.events=recent.concat(current.filter(e=>{
      if(seen.has(e.id)) return false
      if(!e.session) return true
      const prior=previous.rows.get(e.session.key)
      if(!prior) return false
      return e.kind!=='compact'||!prior.seenCompact||prior.startedAt!==state.rows.get(e.session.key).startedAt
    }))
  }
  return state
}
