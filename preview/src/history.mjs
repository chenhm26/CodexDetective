import { demoCycles } from './quota.mjs'
import { demoData, modelIssue, isRemote, clock, formatSpeed } from './sessions.mjs'

export function historyEntry(tab,selected,focus=null) {
  if(focus) return {session:focus}
  if(tab===1&&isRemote(selected)&&selected.supportsHistory) return {session:selected}
  if(isRemote(selected) && [1,3].includes(tab)) return {confirmLocal:true,session:null}
  return {session:tab===1?selected:null}
}

export const findings={
  diff:['名称不同','请求与回包的名称不同，可能是别名、快照或路由差异。仅凭名称不能判断模型降级。'],
  matched:['同名','本批请求与回包的模型名称相同。'],
  missing:['未采集','尚无匹配的回包，无法核对本批模型。未采集不会计入异常。'],
  unknown:['无法核对','收到了回包，但缺少核对所需的模型名称。']
}

// Never include titles, paths, custom model names, identifiers or free-form logs.
export function diagnostic(call) {
  const result=findings[call.category]??findings.unknown
  const time=dayLabel(new Date(call.at*1000))+' '+clock(call.at)
  return ['Codex 侦探姬 · 单批摘要',time+'（本机时间）',
    '速度 '+formatSpeed(call.batch)+' tok/s · 输出 '+(Number.isFinite(call.tokens)?call.tokens:'—')+' tokens',
    '核对结果 · '+result[0],result[1]].join('\n')
}

export const issueKinds = ['diff','unknown']

export function issueCount(total) {
  return issueKinds.reduce((sum,kind)=>sum+total[kind],0)
}

export const dayLabel = date => [date.getFullYear(),date.getMonth()+1,date.getDate()]
  .map(n=>String(n).padStart(2,'0')).join('-')

export function historyWindow(range) {
  if(range.hours!=='custom') return {hours:range.hours}
  if(!range.from || !range.to || range.to<range.from) return null
  const start=new Date(range.from+'T00:00:00')
  const end=new Date(range.to+'T00:00:00')
  end.setDate(end.getDate()+1)
  if(!Number.isFinite(+start) || !Number.isFinite(+end)) return null
  return {start:+start/1000,end:+end/1000}
}

export function historyParams(range,pager,key,kind,view='calls') {
  const period=pager.snapshot??historyWindow(range)
  return period ? {...period,view,key,kind,page:pager.page,size:pager.size} : null
}

export function coverage(t) {
  const checked=t.matched+t.diff
  if(!t.count || !checked) return '—'
  return Number((checked/t.count*100).toFixed(1))+'%'
}

export function describeChecks(t) {
  if(!t.count) return '所选时段暂无回报'
  if(t.missing===t.count) return t.count+' 批均未采集到回包模型，暂时无法核对'
  if(!t.matched && !t.diff) return '没有可核对的模型名称，请查看下方记录'
  if(t.matched===t.count) return '已核对 '+t.count+' 批，模型名称均相同'
  return '已核对 '+(t.matched+t.diff)+' / '+t.count+' 批，'+t.diff+' 批有差异'
}

function summarize(items) {
  const rates=items.map(c=>c.batch).filter(Number.isFinite)
  const sum={count:items.length,priced:0,usd:null,tokens:0,matched:0,diff:0,missing:0,unknown:0,timed:rates.length,
    avg:rates.length?rates.reduce((n,v)=>n+v,0)/rates.length:null,peak:rates.length?Math.max(...rates):null}
  for(const call of items) {
    sum.tokens+=call.tokens
    if(Number.isFinite(call.usd)) {
      sum.usd=Number(((sum.usd??0)+call.usd).toFixed(9))
      sum.priced++
    }
    sum[call.category]++
  }
  return sum
}

// Offline only. The local service calculates the same fields with SQL.
export function demoHistory({hours,start,end,key,kind='all',page=1,size=20,analysis,view,sort,project}) {
  const data=demoData('24')
  start??=data.time-hours*3600
  end??=data.time+0.001
  const sessions=[],items=[],groups=new Map(),projects=new Map()
  for(const [i,row] of data.rows.entries()) {
    const projectKey=row.project||'unknown'
    if(project && projectKey!==project) continue
    const list=row.recent.map((call,j)=>{
      const sample={...call,key:row.key,selected:row.model}
      if(i===1 && j%6===1) Object.assign(sample,{reported:'未采集',status:'未采集',source:''})
      if(i===2 && j===14) Object.assign(sample,{reported:'example-snapshot',status:'名称不同'})
      if(i===3 && j===16) Object.assign(sample,{reported:'未返回模型',status:'未返回模型'})
      sample.category=sample.status==='同名'?'matched':modelIssue(sample.status)?'diff':
        sample.status==='未采集'?'missing':'unknown'
      return sample
    }).filter(c=>c.at>=start&&c.at<end)
    if(!list.length) continue
    if(view==='projects') {
      if(!projects.has(projectKey)) projects.set(projectKey,{key:projectKey,name:row.project||'未识别项目',calls:[],sessionCount:0})
      const group=projects.get(projectKey)
      group.calls.push(...list)
      group.sessionCount++
    }
    sessions.push({...summarize(list),key:row.key,name:row.name,finished:row.finished,at:list.at(-1).at})
    if(!key || key===row.key) items.push(...list)
  }
  for(const c of items) {
    const id=c.requested+'|'+c.reported
    if(!groups.has(id)) groups.set(id,{requested:c.requested,reported:c.reported,count:0,tokens:0,priced:0,usd:0})
    const group=groups.get(id)
    group.count++
    group.tokens+=c.tokens
    group.priced++
    group.usd=Number((group.usd+c.usd).toFixed(9))
  }
  const rows=items.filter(c=>kind==='all'||kind===c.category||(kind==='issues'&&issueKinds.includes(c.category)))
    .sort((a,b)=>b.at-a.at)
  const extra={}
  if(analysis || ['performance','daily','export'].includes(view)) {
    const models=[],days=[]
    if(items.length) {
      const sorted=items.map(c=>c.batch).sort((a,b)=>a-b)
      const stats=summarize(items)
      const model=items[0].requested
      const middle=Math.floor(items.length/2)
      const median=(sorted[middle]+sorted[Math.floor((items.length-1)/2)])/2
      const summary={...stats,checked:stats.matched+stats.diff}
      models.push({...summary,model,median})
      days.push({...summary,day:dayLabel(new Date(data.time*1000)),models:[model],
        costs:[{model,count:stats.count,inputs:stats.count*48600,cached:stats.count*43700,writes:0,output:stats.tokens}]})
    }
    extra.analysis={models,days,cycles:demoCycles(data.time).filter(c=>c.start<end&&c.end>start)}
  }
  const result={start,end,total:summarize(items),ready:true,synced:data.time,items:[],sessions:[],models:[],
    page:1,pages:1,filtered:items.length}
  if(key&&!rows.length) result.allIssues=sessions.reduce((n,s)=>n+issueCount(s),0)
  const take=list=>{
    result.filtered=list.length
    result.pages=Math.max(1,Math.ceil(list.length/size))
    result.page=Math.min(result.pages,page)
    return list.slice((result.page-1)*size,result.page*size)
  }
  const labels=sessions.map(({key,name,finished})=>({key,name,finished}))
  const byMetric=(a,b)=>(b[sort]??-1)-(a[sort]??-1)
  switch(view) {
    case 'choices':
      result.sessions=labels
      result.filtered=labels.length
      break
    case 'sessions':
      if(sort) sessions.sort(byMetric)
      result.sessions=take(sessions)
      break
    case 'projects': {
      const summaries=[...projects.values()].map(({calls,...group})=>({
        ...group,...summarize(calls),at:Math.max(...calls.map(c=>c.at))
      }))
      result.projects=take(summaries.sort(byMetric))
      break
    }
    case 'models': result.models=take([...groups.values()].sort((a,b)=>b.count-a.count));break
    case 'performance': result.analysis={models:take(extra.analysis.models)};break
    case 'daily': result.analysis={days:take(extra.analysis.days)};break
    case 'export': result.analysis=extra.analysis;break
    case 'quota': break
    default: {
      result.items=take(rows)
      const visible=new Set(result.items.map(item=>item.key))
      result.sessions=labels.filter(s=>s.key===key || visible.has(s.key))
      if(!view) {
        result.sessions=sessions
        result.models=[...groups.values()]
        if(analysis) result.analysis=extra.analysis
      }
    }
  }
  return result
}
