import catalog from './rates.json' with {type:'json'}

// USD per million tokens in the same order as pricing.py.
export const editions=new Map(catalog.editions.map(e=>[e.id,e]))
export const currentEdition=catalog.editions.at(-1)
export const sources=catalog.sources
export const checked=currentEdition.checked
export const rates=new Map(Object.entries(currentEdition.models))
export const weeklyTokens=row=>Number.isFinite(row.inputs)&&row.accounted===row.count
  ?row.inputs+row.tokens:null

const dollars=new Map([2,4,6].map(digits=>[digits,
  new Intl.NumberFormat('en-US',{minimumFractionDigits:2,maximumFractionDigits:digits})]))

export function formatUSD(value, compact=false) {
  if(!Number.isFinite(value)) return '—'
  if(value>0 && value<.000001) return '< $0.000001'
  const digits=value<.01?6:value<1&&!compact?4:2
  return '$'+dollars.get(digits).format(value)
}

export function priceHint(row) {
  const lines=['按请求模型的标准 API 价格折算。实际扣款请查看订阅或中转服务账单']
  if(Number.isFinite(row.inputs)) {
    lines.push('输入 '+row.inputs+'（含缓存读取 '+row.cached+'，写入 '+row.writes+'）')
  }
  if(Number.isFinite(row.usd)) lines.push('API 等值 $'+Number(row.usd.toFixed(9)))
  else lines.push('缺少计费字段或模型单价')
  if(row.priced<row.count) lines.push((row.count-row.priced)+' 批未计价')
  if(row.partial) lines.push('仅汇总本机已读取的记录')
  return lines.join('\n')
}

export function cycleStatus(row,now) {
  if(row.early) return '提前重置'
  if(row.end<row.reset) return '已分段'
  return row.end<=now?'已结束':'进行中'
}

export function resetRemaining(row,now) {
  const value=row.remainingAtReset
  const ended=row.end<=now&&(row.early||row.end===row.reset)
  return ended&&Number.isFinite(value)&&value>=0&&value<=100?value:null
}

export function demoPrice(tokens) {
  return costs([{model:'gpt-6.3-astra',count:1,inputs:48600,cached:43700,writes:0,output:tokens}]).usd
}

export function demoCycles(at) {
  const day=86400
  const start=at-day*7+308880
  return [[start,at+308880,600,240000,null],[start-day,start,479,186000,27.5],[start-2*day,start-day,892,375000,0]]
    .map(([from,end,count,tokens,remainingAtReset],i)=>{
      const inputs=count*50000,cached=count*45000
      const usd=costs([{model:'gpt-6.3-astra',inputs,cached,writes:0,count,output:tokens}]).usd
      return {start:from,end,reset:from+7*day,early:i>0,usageDays:i?1:4,count,inputs,cached,writes:0,
        tokens,accounted:count,priced:count,usd,remainingAtReset,remainingReportedAt:i?end-90:null}
    })
}

export function costs(groups, model, mode='current', book=editions) {
  const sum={count:0,inputs:0,cached:0,writes:0,output:0,unpriced:0}
  let usd=0, credits=0
  for(const g of groups) {
    for(const k of ['count','inputs','cached','writes','output']) sum[k]+=g[k]
    const selected=mode==='current'?currentEdition:book.get(mode==='history'?g.edition:mode)
    const key=model??g.model
    const rate=selected&&Object.hasOwn(selected.models,key)?selected.models[key]:null
    if(!rate||(mode!=='current'&&!Number.isInteger(g.floor))) {
      sum.unpriced+=g.count
      continue
    }
    const fresh=g.inputs-g.cached
    const long=mode==='current'?g.long:g.floor>selected.standardLimit
    const [input,read,out,write]=long?rate.long:rate.short
    const [ci,cr,co]=rate.credits
    usd+=(fresh-g.writes)*input+g.cached*read+g.output*out+g.writes*write
    credits+=fresh*ci+g.cached*cr+g.output*co
  }
  const ok=sum.count>0&&!sum.unpriced
  return {...sum,usd:ok?usd/1e6:null,credits:ok?credits/1e6:null}
}

const unavailable=reason=>({value:null,reason})
export const windowName=minutes=>minutes===10080?'周':minutes%60===0?minutes/60+' 小时':minutes+' 分钟'

export function allowance(w) {
  if(w.expired) return unavailable('已到重置时间，等待新的额度回报')
  if(w.used===100) return {value:0,meter:w}
  if(w.remoteIncomplete) return unavailable('本周期远程用量尚未核实，暂不预测套餐剩余')
  if(![w.used,w.delta,w.total].every(Number.isFinite)||w.delta<=0)
    return unavailable('等待本周期额度变化，至少需要 5 个百分点和 20 批用量')
  if(w.delta<5 || w.total<20) {
    const observed=windowName(w.minutes)+'额度已观测 '+w.delta+' 个百分点、'+w.total.toLocaleString('zh-CN')+' 批'
    return {value:null,meter:w,reason:observed+'，至少需要 5 个百分点和 20 批才能预测'}
  }
  const sample=costs(w.sample??[])
  if(w.incomplete || sample.count!==w.total || !sample.credits)
    return unavailable('本周期部分用量或模型费率缺失，暂不推算')
  return {value:sample.credits*(100-w.used)/w.delta,meter:w}
}

export function quotaReport(report) {
  return Array.isArray(report?.windows)&&report.windows.every(w=>
    Number.isFinite(w?.minutes)&&Number.isFinite(w.used)&&Number.isFinite(w.reset))?report:null
}

export function budgets(raw) {
  const report=quotaReport(raw)
  const windows=report?.windows??[]
  const plans=['plus','pro','pro_lite','pro_100','pro_200','pro_500','business','team']
  if(!report || !plans.includes(report.plan)) {
    const status=unavailable(report?'当前套餐没有可核实的积分费率':'等待 Codex 回报订阅额度')
    return {included:status,extra:status}
  }
  const estimates=report.identified===false?[unavailable('暂时无法区分账号，等待新的可核实样本')]:windows.map(allowance)
  const included=estimates.find(e=>e.value===0) ?? estimates.find(e=>e.value===null) ??
    estimates.sort((a,b)=>a.value-b.value)[0] ?? unavailable('没有可用的套餐窗口')
  const extra=Number.isFinite(report.balance)?{value:report.balance}:
    unavailable(report.unlimited?'未设固定积分上限':'未回报额外积分余额')
  return {included,extra}
}

export function project(period, budget, mode='current') {
  return Array.from(rates.keys(),model=>{
    const c=costs(period,model)
    const ratio=Number.isFinite(budget)&&c.credits>0?budget/c.credits:null
    const sample=mode==='current'?c:costs(period,model,mode)
    return {model,...sample,batches:ratio===null?null:Math.floor(c.count*ratio),
      remainingOutput:ratio===null?null:Math.floor(c.output*ratio),
      remainingUsd:ratio===null?null:c.usd*ratio}
  })
}

export function rateBreakdown(period){
  const groups=new Map()
  for(const g of period){
    const key=g.edition??null
    if(!groups.has(key))groups.set(key,[])
    groups.get(key).push(g)
  }
  return Array.from(groups,([id,batches])=>({id,...costs(batches,null,'history')}))
    .sort((a,b)=>(editions.get(b.id)?.start??0)-(editions.get(a.id)?.start??0))
}

export function demoQuota(data) {
  const {count,tokens}=data.total
  const edition=catalog.editions.findLast(e=>e.start<=data.synced)?.id??null
  const period=count?[{model:'gpt-6.3-astra',long:0,floor:0,edition,count,inputs:count*48600,
    cached:count*43700,writes:0,output:tokens}]:[]
  const sample=[{model:'gpt-6.3-astra',long:0,count:600,inputs:30000000,
    cached:27000000,writes:0,output:240000}]
  const at=new Date(2026,11,21,11,1,52).getTime()/1000
  const week={minutes:10080,used:36,reset:at+308880,total:600,remoteCount:200,delta:12,
    start:at-86400,end:at-650,sample}
  return {period,tariff:currentEdition.id,remoteCount:Math.floor(count/3),cycles:demoCycles(at),cycleCount:3,cyclePage:1,cyclePages:1,
    report:{plan:'pro',at,balance:1800,windows:[week]}}
}
