import { dayLabel } from './history.mjs'
import { clock, count } from './sessions.mjs'
import { costs, demoQuota } from './quota.mjs'

// Use local civil dates throughout, including on daylight saving transitions.
const noon=day=>new Date(day+'T12:00:00')

export function quotaCheckText({state,checked},format=clock) {
  if(state==='checking') return '正在核对额度…'
  const reason={
    unavailable:'未找到本机 Codex',
    failed:'核对失败，请检查登录和网络',
    account:'无法确认是同一账号，沿用会话回报',
    delayed:'已忽略旧回报',
    disconnected:'暂时无法连接侦探姬'
  }[state]
  const last=checked?'上次核对 '+format(checked):null
  return [reason,last].filter(Boolean).join(' · ')||'等待核对额度'
}

export function lastDay(end) {
  const date=noon(end)
  date.setDate(date.getDate()-1)
  return dayLabel(date)
}

export function monthDays(row,days) {
  const values=new Map(days.map(d=>[d.day,d]))
  const result=[]
  for(const date=noon(row.start);date<noon(row.end);date.setDate(date.getDate()+1)) {
    const day=dayLabel(date)
    result.push(values.get(day)??{day})
  }
  return result
}

export function tokenLabel(row) {
  if(!row.count) return '—'
  const incomplete=row.partial||row.accounted<row.count
  return (incomplete?'≥ ':'')+count((row.inputs??0)+row.tokens)
}

export function monthlyMeter(limit,now) {
  if(!limit) return null
  const expired=now>=limit.reset
  return {...limit,expired,remaining:expired||limit.unlimited?null:limit.remaining}
}

function sampleDays() {
  return Array.from({length:82},(_,i)=>{
    const day=dayLabel(new Date(2026,11,21-i))
    const count=50+(i*79+130)%256
    const tokens=count*(302+i*13%167)
    const inputs=count*50000,cached=count*45000,writes=0
    const {usd,credits}=costs([{model:'gpt-6.3-astra',count,inputs,cached,writes,output:tokens}])
    return {day,count,tokens,inputs,cached,writes,accounted:count,priced:count,usd,credits}
  })
}

// Group the same offline examples on every change of billing date.
export function demoPeriods({view,anchor=1}) {
  const {report,cycles}=demoQuota({total:{count:0,tokens:0}})
  const base={ready:true,now:report.at,synced:report.at,report,page:1,pages:1}
  if(view.startsWith('weeks')) return {...base,items:cycles,filtered:cycles.length}
  const source=sampleDays()
  const items=[]
  for(const row of source) {
    if(!items.length||row.day<items.at(-1).start) {
      const date=noon(row.day)
      const month=date.getMonth()-(date.getDate()<anchor?1:0)
      const boundary=n=>dayLabel(new Date(date.getFullYear(),month+n,
        Math.min(anchor,new Date(date.getFullYear(),month+n+1,0).getDate())))
      items.push({start:boundary(0),end:boundary(1),last:row.day,active:!items.length})
    }
    const period=items.at(-1)
    period.first=row.day
    for(const [key,value] of Object.entries(row)) {
      if(key!=='day') period[key]=(period[key]??0)+value
    }
  }
  items.at(-1).partial=items.at(-1).first>items.at(-1).start
  const current=items[0]
  const days=source.filter(d=>d.day>=current.start).reverse()
  return {...base,anchor,current,days,items,filtered:items.length}
}
