import { useEffect, useRef, useState } from 'react'
import { Download, ScanSearch, TrendingDown } from 'lucide-react'
import { count, formatSpeed } from './sessions.mjs'
import { dayPrice, reportFile } from './insights.mjs'
import { Fee } from './Fee.jsx'
import { readLocal, saveReport } from './local.mjs'
import { demoHistory } from './history.mjs'
import { demoPeriods } from './subscription.mjs'

function download(data,format,signal) {
  const file=reportFile(data,format)
  if(document.getElementById('root')?.dataset.runtime==='rust')
    return saveReport(window,file,format,signal)
  const type=format==='csv'?'text/csv;charset=utf-8':'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
  const url=URL.createObjectURL(new Blob([file],{type}))
  const link=document.createElement('a')
  link.href=url
  const title=data.period==='months'?'月度用量-'+data.anchor+'日起算':
    data.period==='weeks'?'周额度周期':'统计-'+data.analysis.days[0].day
  link.download='Codex侦探姬-'+title+'.'+format
  link.click()
  setTimeout(()=>URL.revokeObjectURL(url),30000)
}

export function ExportReport({data,live,period}) {
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState(false)
  const task=useRef(null)
  useEffect(()=>()=>task.current?.abort(),[])
  if(!(period?data?.filtered:data?.total?.count)) return null
  async function save(format) {
    if(task.current) return
    const controller=new AbortController()
    task.current=controller
    setBusy(true)
    setError(false)
    const params=period?{view:period+'_export'}:{view:'export',start:data.start,end:data.end}
    if(period==='months') params.anchor=data.anchor
    try {
      const full=live?await readLocal('/history?'+new URLSearchParams(params),controller.signal):
        period?demoPeriods(params):demoHistory(params)
      if(!(period?full.items?.length:full.analysis?.days?.length)) throw new Error('所选时段暂无可导出的数据')
      if(!controller.signal.aborted) await download({...full,period},format,controller.signal)
    } catch(error) {
      if(!controller.signal.aborted) {
        console.error(error)
        setError(true)
      }
    } finally {
      task.current=null
      if(!controller.signal.aborted) setBusy(false)
    }
  }
  return <div className="exports" title={period?'导出全部已记录周期，不含会话名称和原始 ID':
    '导出日报、模型表现及与所选时段相交的完整周额度周期，不含会话名称和原始 ID'}>
    <Download aria-hidden="true"/>
    <span className="export-label">导出脱敏报表</span>
    {busy&&<span role="status">正在汇总</span>}
    {error&&<span role="alert">导出失败，请重试</span>}
    <button disabled={busy} onClick={()=>save('csv')} aria-label="导出脱敏 CSV">CSV</button>
    <button disabled={busy} onClick={()=>save('xlsx')} aria-label="导出脱敏 Excel">Excel</button>
  </div>
}

export function Insights({data,daily}) {
  const {days=[],models=[]}=data.analysis??{}
  const alerts=data.alerts??[]
  const empty=<div className="empty">该时段暂无可分析的回报</div>
  if(daily&&!days.length) return empty
  if(daily) return <table className="insights daily">
    <thead><tr>{['日期','请求模型','批次','输出 tokens','已核对','有差异','API 等值'].map(label=><th key={label}>{label}</th>)}</tr></thead>
    <tbody>{days.map(d=>{
      const price=dayPrice(d)
      return <tr key={d.day}>
        <td>{d.day}</td><td title={d.models.join('、')}>{d.models.join('、')}</td>
        <td data-label="批次">{count(d.count)}</td><td data-label="输出 tokens" className="speed">{count(d.tokens)}</td>
        <td data-label="已核对">{count(d.checked)}</td>
        <td data-label="有差异" className={d.diff?'warning':''}>{count(d.diff)}</td>
        <td data-label="API 等值"><Fee row={{...d,usd:price}}/></td>
      </tr>
    })}</tbody>
  </table>
  return <>
    <section className={'diagnosis'+(alerts.length?' flagged':'')} aria-label="今日速度复查">
      {alerts.length?<TrendingDown/>:<ScanSearch/>}
      <div><b>今日速度复查</b>
        {alerts.map((a,i)=><p key={i}>{a.custom&&'自定义渠道 · '}{a.model} · {a.effort} · {a.length} tokens
          近期两组中位数为 {a.previous} 和 {a.recent} tok/s，历史中位数为 {a.baseline} tok/s。</p>)}
        {!alerts.length&&<span>{data.compared?.length?'已比较 '+data.compared.length+' 组，未见持续降速':'样本不足，暂时无法比较'}</span>}
        {!alerts.length&&data.compared?.slice(0,2).map((a,i)=><p key={i}>{a.custom&&'自定义渠道 · '}{a.model} · {a.effort} · {a.length} tokens
          最近两组中位数 {a.previous}、{a.recent} tok/s，历史 {a.baseline} tok/s。</p>)}
        <details><summary>如何判断降速</summary>
          今日复查仅使用本机记录，切换统计时段不影响结果。
          按已知提供方、请求模型、推理档位和输出长度分组。过去 14 个完整自然日需至少 30 批且跨 3 天。
          今天最近两组各 10 批的中位速度均低于历史中位数的 70% 才提醒。缺少档位或样本时跳过。
          工具等待也可能影响速度，降速无法证明更换了模型。
        </details>
      </div>
    </section>
    {!models.length?empty:<table className="insights performance">
      <thead><tr>{['请求模型','计时批次','中位 tok/s','平均 tok/s','峰值 tok/s','输出 / API 等值','核对差异'].map(label=><th key={label}>{label}</th>)}</tr></thead>
      <tbody>{models.map(m=><tr key={m.model}>
        <td title={m.model}>{m.model}</td><td data-label="计时批次">{count(m.timed)}</td>
        <td data-label="中位 tok/s" className="speed">{formatSpeed(m.median)}</td>
        <td data-label="平均 tok/s">{formatSpeed(m.avg)}</td><td data-label="峰值 tok/s">{formatSpeed(m.peak)}</td>
        <td data-label="输出 / 费用" className="with-cost">{count(m.tokens)}<Fee row={m}/></td>
        <td data-label="核对差异" className={m.diff?'warning':''}>{m.checked?count(m.diff)+' / '+count(m.checked):'暂无证据'}</td>
      </tr>)}</tbody>
    </table>}
  </>
}
