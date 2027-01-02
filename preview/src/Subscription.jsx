import { useEffect, useRef, useState } from 'react'
import { Button } from 'framework7-react'
import { ArrowLeft, CalendarDays, RefreshCw } from 'lucide-react'
import { Pager, Period, useHistory } from './History.jsx'
import { Segments } from './Controls.jsx'
import { Meters, QuotaView, WeeklyUsage } from './Quota.jsx'
import { ResetTimeline } from './ResetTimeline.jsx'
import { ExportReport } from './Insights.jsx'
import { Fee } from './Fee.jsx'
import { clock, count } from './sessions.mjs'
import { dayLabel, historyParams } from './history.mjs'
import { currentEdition, formatUSD, quotaReport } from './quota.mjs'
import { lastDay, monthDays, quotaCheckText, tokenLabel } from './subscription.mjs'

const sections=[['months','月度用量'],['weeks','周额度周期'],['quota','模型换算']]
const anchors=Array.from({length:31},(_,i)=>i+1)
const dates=row=>row.start+' 至 '+lastDay(row.end)
const credits=row=>row.credits==null?'—':(row.partial||row.priced<row.count?'≥ ':'')+
  row.credits.toLocaleString('zh-CN',{maximumFractionDigits:row.credits<0.01?8:2})

function DailyChart({current,days}) {
  const [selected,setSelected]=useState(null)
  const [money,setMoney]=useState(false)
  const rows=monthDays(current,days)
  const value=d=>money?d.usd:d.count?(d.inputs??0)+d.tokens:null
  const max=Math.max(1,...rows.map(value))
  const index=selected??rows.findIndex(d=>d.day===current.last)
  const reading=rows[index]
  const describe=d=>d.day+' · '+count(d.count)+' 批 · '+tokenLabel(d)+' tokens · '+
    (d.priced<d.count&&d.usd!=null?'≥ ':'')+formatUSD(d.usd)
  const readingText=reading?.count?describe(reading):reading?reading.day+' · 暂无记录':'本期暂无记录'
  function move(e) {
    const steps={ArrowLeft:-1,ArrowRight:1,Home:-rows.length,End:rows.length}
    if(!(e.key in steps)) return
    e.preventDefault()
    setSelected(Math.max(0,Math.min(rows.length-1,index+steps[e.key])))
  }
  return <div className="daily-chart">
    <div className="daily-heading">
      <h3>每日用量</h3>
      <Segments label="每日用量指标" value={money} onChange={setMoney}
        options={[[false,'Tokens'],[true,'API 等值']]}/>
    </div>
    <div className="reading-day">{readingText}</div>
    <div className="day-bars" role="slider" aria-label="逐日查看用量" tabIndex={0}
      aria-valuemin={1} aria-valuemax={rows.length} aria-valuenow={Math.max(1,index+1)}
      aria-valuetext={readingText} onKeyDown={move}
      onPointerLeave={e=>{if(e.pointerType==='mouse') setSelected(null)}} onBlur={()=>setSelected(null)}>
      {rows.map((d,i)=><div key={d.day} data-active={i===index}
        onPointerEnter={()=>setSelected(i)} onClick={()=>setSelected(i)}>
        <span style={{height:(value(d)??0)/max*100+'%'}} data-empty={value(d)==null}/>
      </div>)}
    </div>
    <div className="day-axis"><span>{current.start.slice(5)}</span>
      <span>{rows[Math.floor(rows.length/2)].day.slice(5)}</span><span>{lastDay(current.end).slice(5)}</span></div>
  </div>
}

function MonthlyUsage({data}) {
  const {current,days,items}=data
  const missing=current.count-current.priced
  return <div className="monthly-usage">
    <div className="month-focus">
      <div className="month-sums">
        <div className="month-title"><h3>本期用量</h3><span>{dates(current)}</span></div>
        <dl>
          <div><dt>总 Tokens</dt><dd>{tokenLabel(current)}</dd></div>
          <div><dt>API 等值 · USD</dt><dd><Fee row={current}/></dd></div>
          <div><dt>请求批次</dt><dd>{count(current.count)}</dd></div>
          <div><dt>标准积分等值</dt><dd>{credits(current)}</dd></div>
        </dl>
        <div className="month-note">
          {current.partial&&<span className="warning">部分记录 · </span>}
          {current.first?'记录从 '+current.first+' 开始':'等待用量记录'}
          {missing>0&&<span className="warning"> · {count(missing)} 批未计价</span>}
        </div>
      </div>
      <DailyChart key={current.start} {...{current,days}}/>
    </div>
    <div className="weekly-heading">
      <h3>月度记录</h3>
      <span>本机与远程实测 · 周额度重置不影响月汇总</span>
    </div>
    {!items.length?<div className="quota-empty">尚无已记录的用量</div>:
      <table className="months">
        <thead><tr>{['统计周期','批次','输入 tokens','缓存读取','输出 tokens','总 tokens','标准积分等值','API 等值 USD']
          .map(label=><th key={label}>{label}</th>)}</tr></thead>
        <tbody>{items.map(row=><tr key={row.start} className={row.active?'current-month':''}>
          <td title={dates(row)}><time>{row.start}</time> 至 <time>{lastDay(row.end)}</time>
            <span className={row.active?'good':'cycle-state'}>{row.active?'进行中':'已结束'}{row.partial?' · 部分记录':''}</span></td>
          <td data-label="批次">{count(row.count)}</td>
          <td data-label="输入">{row.accounted<row.count&&row.inputs!=null?'≥ ':''}{count(row.inputs)}</td>
          <td data-label="缓存读取">{count(row.cached)}</td>
          <td data-label="输出">{count(row.tokens)}</td>
          <td data-label="总 tokens" className="token-total">{tokenLabel(row)}</td>
          <td data-label="标准积分等值">{credits(row)}</td>
          <td data-label="API 等值"><Fee row={row}/>
            {row.priced<row.count&&<span className="warning">{count(row.count-row.priced)} 批未计价</span>}</td>
        </tr>)}</tbody>
      </table>}
    <p className="quota-hint">汇总已读取的设备用量，可能涉及多个账号。输入已含缓存，≥ 表示已知下限。API 等值与标准积分按请求模型估算，仅供对比。起算日只影响本机分组，遇到短月取当月最后一天。</p>
  </div>
}

function DeviceSummary({sync}){
  if(!sync?.enabled)return null
  const remaining=used=>Number((100-used).toFixed(2))+'%'
  const label={offline:sync.checked?'同步中断，保留上次结果':'暂时无法同步',connecting:'正在等待同步',
    waiting:'等待本机额度回报',account:'账号已变化，已暂停'}[sync.state]
  return <div className="quota-hint">
    <b>多设备同步</b>　{label||'更新于 '+clock(sync.checked)}
    {sync.devices>0&&<div>同一时区的 {sync.devices} 台设备 · 今日 {count(sync.batches)} 批 · 输出 {count(sync.output)} Token</div>}
    {sync.at&&<div>其他设备的较新回报（{clock(sync.at)}）
      {sync.short!=null&&' · 5 小时剩余 '+remaining(sync.short)}
      {sync.weekly!=null&&' · 本周剩余 '+remaining(sync.weekly)}
      {sync.balance!=null&&' · '+sync.balance+' 积分'}</div>}
    {sync.devices>0&&<small>仅合计各设备已核实的本机记录。套餐仪表和换算仍按本机回报。</small>}
  </div>
}

function QuotaRefresh({tools}) {
  const {quotaCheck:check,busy,send,disconnected,quotaError}=tools
  const checking=check.state==='checking'||busy==='quota.refresh'
  const disabled=!!busy||checking||disconnected
  const state=disconnected||quotaError?'disconnected':checking?'checking':check.state
  const stamp=at=>dayLabel(new Date(at*1000)).slice(5)+' '+clock(at)
  return <div className="quota-refresh">
    <span role="status">{quotaCheckText({state,checked:check.checked},stamp)}</span>
    <Button type="button" disabled={disabled} aria-disabled={disabled} aria-busy={checking}
      title="通过本机 Codex 查询当前账号的额度，不会发起模型任务" onClick={()=>{if(!disabled)send('quota.refresh')}}>
      <RefreshCw aria-hidden="true"/>刷新额度
    </Button>
  </div>
}

export function Subscription({live,tools,billingDay,setBillingDay,onState,back,resets,prefs}) {
  const opened=useRef(false)
  useEffect(()=>{
    if(opened.current||!live||!tools.quotaCheck||tools.busy||tools.disconnected)return
    opened.current=true
    if(tools.quotaCheck.automatic!==false&&tools.quotaCheck.state!=='checking')tools.send('quota.refresh')
  },[live,tools])
  const [view,setView]=useState('months')
  const [rateMode,setRateMode]=useState('current')
  const [pager,setPager]=useState({page:1,size:20})
  const [sample,setSample]=useState(()=>{
    const today=live?dayLabel(new Date()):'2026-12-21'
    return {hours:'24',from:today,to:today}
  })
  const months=view==='months'
  const projection=view==='quota'
  const params=projection?historyParams(sample,pager,'','all','quota'):{view,page:pager.page,size:pager.size}
  if(months&&billingDay) params.anchor=billingDay
  if(projection&&params) params.tariff=currentEdition.id
  const {data,previous,failed,query}=useHistory(live,params,onState,!!pager.snapshot,tools.quotaCheck?.checked)
  const pending=!!params&&!failed&&!data
  const ready=data?.ready
  const report=quotaReport(projection?data?.quota?.report:data?.report)
  const now=live?Date.now()/1000:report?.at
  const timeline=ready&&(!live||resets)&&<>
    <DeviceSummary sync={resets?.deviceSync}/>
    <ResetTimeline feed={resets} {...{report,live,now}} stale={failed||live&&now-report?.at>900}/>
  </>
  const anchor=billingDay??data?.anchor??previous?.anchor??1
  const reset=()=>setPager({page:1,size:pager.size})
  function changeAnchor(event) {
    const day=Number(event.target.value)
    setBillingDay(day)
    reset()
    if(tools.desktop) tools.send('billing.day',{day})
  }
  return <section className="records history subscription" aria-label="订阅额度">
    <div className="toolbar">
      <Segments label="订阅视图" options={sections} value={view}
        onChange={next=>{if(view!==next){setView(next);reset()}}}/>
      {months&&<label className="anchor" title="选择每月续费日。桌面版会记住此设置">
        <CalendarDays/><span>起算日</span>
        <select aria-label="每月起算日" value={anchor} onChange={changeAnchor} disabled={!!tools.busy||!ready}>
          {anchors.map(day=><option value={day} key={day}>{day===1?'自然月 · 1 日':'每月 '+day+' 日'}</option>)}
        </select>
      </label>}
      {projection?<Period range={sample} change={setSample} live={live}/>:
        <ExportReport key={view+anchor} {...{data,live}} period={view}/>}
      <button className="back" onClick={back} aria-label="返回实时会话"><ArrowLeft/><span>返回实时会话</span></button>
    </div>
    {months&&tools.billingError&&<div role="alert" className="notice">起算日仅本次生效。{tools.billingError}</div>}
    {failed&&<div role="alert" className="notice">历史同步中断，正在重试</div>}
    {data?.refreshing&&<div className="catchup" role="status">正在补读历史 {data.progress.join(' / ')}</div>}
    <div className="scroll" aria-busy={pending} key={query}>
      {live&&tools.quotaCheck&&<QuotaRefresh tools={tools}/>}
      {(projection?data?.quota:data)?.customProviders&&<p className="quota-hint">
        {projection?'模型换算和套餐预测已排除自定义渠道。可在统计分析中查看这些批次。':
          '用量统计包括自定义渠道。套餐余量只反映 Codex 账号，不含中转站余额。'}</p>}
      {!params?<div className="empty">请选择有效的起止日期</div>:!ready?
        <div className="empty">{failed?'暂时无法读取订阅数据':'正在读取用量…'}</div>:
        projection?<QuotaView {...{data,report,live,failed,now,prefs,rateMode,setRateMode}}>{timeline}</QuotaView>:
        <section className="quota-view">
          <Meters {...{report,live,now,prefs}} stale={failed||live&&now-report?.at>900}/>
          {timeline}
          {months?<MonthlyUsage data={data}/>:<WeeklyUsage cycles={data.items} now={data.now}/>}
        </section>}
    </div>
    {ready&&<footer>
      <span className="updated">{!live?'离线示例':data.synced?'更新于 '+clock(data.synced):'本机缓存'}</span>
      {!projection&&<><span className="page-total" aria-live="polite">共 {count(data.filtered)} 个{months?'月度':'周'}周期</span>
        {data.filtered>10&&<Pager {...{pager,setPager,data}} loading={pending}/>}</>}
    </footer>}
  </section>
}
