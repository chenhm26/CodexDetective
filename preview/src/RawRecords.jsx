import { useLayoutEffect, useState } from 'react'
import { ArrowLeft, ArrowRight, Download, RefreshCw } from 'lucide-react'
import { count } from './sessions.mjs'
import { formatUSD } from './quota.mjs'

export function RawRecords({tools}) {
  const {records,send,busy,session,feedback}=tools
  const {rows=[],page=1,pages=1,filtered=0,differences=false,snapshot}=records??{}
  const [index,setIndex]=useState(0)
  const [requestedFilter,setRequestedFilter]=useState(false)
  const selected=rows[index]
  // Keep the current row and scroll position until a new page actually arrives.
  useLayoutEffect(()=>setIndex(0),[records])
  function move(next,onlyDifferences=differences,version=snapshot) {
    setRequestedFilter(onlyDifferences)
    send('records',{key:session.key,page:next,differences:onlyDifferences,snapshot:version})
  }
  return <div className="raw-records" aria-busy={busy==='records'}>
    <div className="raw-bar">
      <strong title={session.name}>{session.name}</strong>
      <label><input type="checkbox" checked={busy==='records'?requestedFilter:differences} disabled={!records||!!busy}
        onChange={e=>move(1,e.target.checked)}/>只看名称差异</label>
      <button className="secondary" disabled={!!busy}
        onClick={()=>move(1,differences,null)}><RefreshCw/>刷新明细</button>
      <button className="primary" disabled={!filtered||!!busy}
        onClick={()=>send('export',{key:session.key,differences,snapshot})}><Download/>导出 CSV</button>
    </div>
    <div className="raw-summary" role="status">
      {busy==='records'?'正在读取明细…':records&&<>当前日志 {count(records.total)} 条 · 未采集 {count(records.missing)} · 未返回模型 {count(records.noModel)} · 名称差异 {count(records.different)}</>}
    </div>
    <div className="raw-list" key={snapshot+'-'+page+'-'+differences}>
      <div className="raw-row raw-head">{['回报时间 / API 等值','轮次选择','请求模型','回包模型','核对结果','上批 tok/s'].map(s=><span key={s}>{s}</span>)}</div>
      {rows.map((r,i)=><button className="raw-row" key={i} aria-pressed={index===i}
        onClick={()=>setIndex(i)}>
        <span>{r.time}<b className="api-fee">{formatUSD(r.usd)}</b></span>
        <span title={r.selected}>{r.selected}</span>
        <span title={r.requested}><small>请求</small>{r.requested}</span>
        <span title={r.reported}><small>回包</small>{r.reported}</span>
        <span className={r.difference?'warning':r.status==='同名'?'good':''}>{r.status==='未知'?'未采集':r.status}</span>
        <span>{r.rate}</span>
      </button>)}
      {records&&!rows.length&&!busy&&<p className="raw-empty">{differences?'没有名称差异':'当前日志暂无可读请求'}</p>}
    </div>
    <div className="raw-pager">
      <span>共 {count(filtered)} 条</span>
      <button aria-label="明细上一页" disabled={page===1||!!busy} onClick={()=>move(page-1)}><ArrowLeft/></button>
      {page} / {pages}
      <button aria-label="明细下一页" disabled={page===pages||!!busy} onClick={()=>move(page+1)}><ArrowRight/></button>
    </div>
    {selected&&<dl className="raw-fields">
      <div className="compact-info"><dt>轮次选择</dt><dd>{selected.selected}</dd></div>
      <div className="compact-info"><dt>上批速度</dt><dd>{selected.rate==='—'?'—':selected.rate+' tok/s'}</dd></div>
      {[['回包依据',selected.source],['提供方',records.provider],['推理强度',selected.effort],
        ['输入（含缓存）',count(selected.inputs)],['缓存读取',count(selected.cached)],['缓存写入',count(selected.writes)],
        ['本批输出',count(selected.output)],['API 等值',formatUSD(selected.usd)],['该轮另有报告',selected.notice],
        ['响应 ID',selected.response],['轮次 ID',selected.turn]]
        .map(([label,value])=><div key={label}><dt>{label}</dt><dd>{value||'—'}</dd></div>)}
    </dl>}
    <p className="raw-note">导出包含筛选后的所有页和原始 ID，分享前请脱敏。轮次报告不一定对应单笔请求。</p>
    {feedback?.text&&<p role="status" className="good">{feedback.text}</p>}
  </div>
}
