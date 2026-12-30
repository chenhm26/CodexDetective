import { useState } from 'react'
import { BellRing, ChevronRight, Wallet } from 'lucide-react'
import { Segments } from './Controls.jsx'
import { clock, count } from './sessions.mjs'
import { dayLabel } from './history.mjs'
import { budgets, costs, currentEdition, cycleStatus, editions, formatUSD, project, rateBreakdown,
  resetRemaining, sources, weeklyTokens, windowName } from './quota.mjs'
import { Fee } from './Fee.jsx'
import './quota.css'
import { monthlyMeter } from './subscription.mjs'
import {pace} from './insights.mjs'
import { resetSummary, timeUntil } from './resets.mjs'
import { freshMeter, quotaLow } from './alerts.mjs'

const planName = (plan,suffix='') => plan ? plan[0].toUpperCase()+plan.slice(1).replaceAll('_',' ')+suffix : '套餐未知'
const timestamp = at => dayLabel(new Date(at*1000)).slice(5)+' '+clock(at).slice(0,5)
const localDate = at => dayLabel(new Date(at*1000))+' '+clock(at)
const pct = n => Number(n.toFixed(2))+'%'
const decimal = n => Number.isFinite(n)?n.toLocaleString('zh-CN',{maximumFractionDigits:2}):'—'
const usd = n => Number.isFinite(n)?(n>0&&n<.01?'< $0.01':'$'+n.toLocaleString('en-US',{
  minimumFractionDigits:2,maximumFractionDigits:2})):'—'

export function QuotaLink({table,open,prefs}) {
  const meter=table.meter
  const alert=table.resets&&resetSummary(table.resets,meter?.plan,timestamp)
  if(!meter&&!alert?.announced) return null
  const name=meter?planName(meter.plan,' 套餐'):'重置预告'
  const period=meter&&windowName(meter.minutes)
  const label=meter&&(freshMeter(meter,table.time)?period+'额度剩余':'上次 · '+period+'余量')
  const remaining=meter&&pct(100-meter.used)
  const note=alert?.referenceDays?'（历史参考，低置信度）':alert?.estimated?'（AI 估算，低置信度）':''
  const notice=alert?.announced&&'额度重置预告 · '+alert.label+note
  const description=[name,meter&&label+' '+remaining,notice].filter(Boolean).join('，')
  return <button className="quota-link" data-low={quotaLow(meter,table.time,prefs)||undefined} aria-label="查看订阅额度" onClick={open}
    aria-description={description}
    title={notice||'订阅额度 · '+timestamp(meter.at)+' 回报'}>
    <span className="quota-name">{alert?.announced?<BellRing aria-hidden="true"/>:<Wallet aria-hidden="true"/>}
      <span className="quota-caption">
        <span>{name}</span>
        {meter&&alert?.announced&&<span className="reset-alert">有预告</span>}
      </span>
      <ChevronRight aria-hidden="true"/>
    </span>
    {meter&&<>
      <span className="quota-left"><span>{label}</span><b>{remaining}</b></span>
      <progress value={100-meter.used} max="100" aria-label="剩余额度"/>
    </>}
  </button>
}

function Outlook({w,now,identified}) {
  if(identified===false) return <small>账号未确认，暂不预测</small>
  const result=pace(w,now)
  return result.at?<small className="warning"><span>照此速度，</span><span>预计 {timestamp(result.at)} 用完</span></small>:
    <small title="至少 20 批，覆盖 5 分钟，已用比例增加至少 5 个百分点">{result.text}</small>
}

function WindowMeter({w,report,now,stale,prefs}) {
  const meter={...w,at:report.at}
  const active=!stale&&freshMeter(meter,now)
  const low=active&&quotaLow(meter,now,prefs)
  return <div className="window" data-stale={!active||undefined}>
    <small>{windowName(w.minutes)}额度{w.expired?' · 已到期':!active?' · 上次回报':''}
      {low&&<> · <span className="warning">已达 {prefs.low}% 提醒线</span></>}</small>
    <div className="meter-value">
      <strong className={!active?'muted':low?'warning':'good'}>{w.expired?'待更新':pct(100-w.used)}</strong>
      {!w.expired && <><span>剩余</span><progress aria-label={windowName(w.minutes)+'额度剩余'}
        max="100" value={100-w.used}/></>}
    </div>
    <small className="meter-note" title={'已用 '+pct(w.used)}>
      <span>{timestamp(w.reset)} 重置</span>
      {!w.expired&&w.reset>now&&<span>还有 {timeUntil(w.reset-now)}</span>}
    </small>
    {active&&<Outlook w={w} now={now} identified={report.identified}/>}
  </div>
}

export function Meters({report,stale,live,now,prefs}) {
  const month=monthlyMeter(report?.monthly,now)
  const amount=n=>month?.unit==='usd'?usd(n):decimal(n)+' 积分'
  if(!report) return <p className="notice">尚未收到套餐回报，仍可对比相同用量的 API 价格。</p>
  return <div className="quota-meters" data-windows={report.windows.length}>
    <div>
      <small>订阅套餐</small>
      <strong>{planName(report.plan)}</strong>
      <small>{live?'回报于 ':'离线示例 · '}{timestamp(report.at)}</small>
    </div>
    {report.windows.map(w=><WindowMeter key={w.minutes} {...{w,report,now,stale,prefs}}/> )}
    <div className="window official-month">
      <small>官方月限额{month && stale?' · 上次回报':''}</small>
      {!month?<><strong>未提供</strong><small>下方按实测记录统计用量</small></>:
        month.expired?<><strong>待更新</strong><small>{timestamp(month.reset)} 已到期</small></>:
        month.unlimited?<strong>不限额</strong>:
        <div className="meter-value">
          <strong className={month.remaining<=10?'warning':'good'}>{pct(month.remaining)}</strong>
          <span>剩余</span><progress aria-label="官方月限额剩余" max="100" value={month.remaining}/>
        </div>}
      {month&&!month.expired&&<small className="meter-note">
        <span>已用 {amount(month.used)}{!month.unlimited&&' / '+amount(month.limit)}</span>
        <span>{timestamp(month.reset)} 重置</span>
      </small>}
    </div>
    <div>
      <small>额外积分余额</small>
      <strong>{report.unlimited?'不限量':decimal(report.balance)}</strong>
      <small>与套餐分开计算</small>
    </div>
  </div>
}

function duration(seconds) {
  const minutes=Math.floor(seconds/60)
  if(minutes<1) return '不足 1 分钟'
  const days=Math.floor(minutes/1440),hours=Math.floor(minutes%1440/60)
  return [days&&days+'天',hours&&hours+'小时',!days&&minutes%60&&minutes%60+'分钟'].filter(Boolean).join(' ')
}

function ResetRemaining({cycle,now}) {
  const remaining=resetRemaining(cycle,now)
  if(remaining===null) {
    let hint='没有重置前的周额度记录'
    if(cycle.end>now) hint='本周期还未结束'
    else if(!cycle.early&&cycle.end<cycle.reset) hint='账号或套餐发生变化'
    return <td data-label="重置前剩余" className="muted" title={hint}>—</td>
  }
  const at=cycle.remainingReportedAt
  const hint=Number.isFinite(at)?'最后一次周额度回报时间为 '+localDate(at):undefined
  return <td data-label="重置前剩余" className="reset-remaining" title={hint}>
    {remaining>0&&remaining<.01?'<0.01%':pct(remaining)}</td>
}

export function WeeklyUsage({cycles,now}) {
  const [daily,setDaily]=useState(false)
  return <section className="weekly-usage" aria-label="周额度周期">
    <div className="weekly-heading">
      <h3>周额度周期</h3>
      <span>余量取自重置前最后一次本机回报</span>
      {!!cycles.length&&<Segments label="统计方式" value={daily} onChange={setDaily}
        options={[[false,'总量'],[true,'按使用日平均']]}/>}
    </div>
    {!cycles.length?<p className="quota-hint">等待 Codex 回报周额度，收到后自动记录本周期用量。</p>:
      <><table className="weeks">
        <thead><tr>{['周期开始','结束 / 预计重置','重置前剩余','批次','输入 tokens','缓存读取','输出 tokens','总 tokens','API 等值 USD']
          .map(h=><th key={h} scope="col">{h}</th>)}</tr></thead>
        <tbody>{cycles.map(c=>{
          const status=cycleStatus(c,now)
          const active=status==='进行中'
          const average=value=>daily?(c.usageDays&&Number.isFinite(value)?value/c.usageDays:null):value
          const number=value=>decimal(average(value))
          const span=duration(Math.min(now,c.end)-c.start)
          return <tr key={c.start} className={active?'current-week':''}>
            <td data-label="开始" title={localDate(c.start)}>{timestamp(c.start)}
              <span className={active?'good':'cycle-state'}>{status}</span></td>
            <td data-label={active?'预计重置':'结束'} title={localDate(c.end)}>{timestamp(c.end)}
              <span className="cycle-state">{active?'已过 ':'共 '}{span}</span>
              {daily&&<span className="cycle-state">{c.usageDays?'使用 '+c.usageDays+' 天':'无天数记录'}</span>}</td>
            <ResetRemaining cycle={c} now={now}/>
            <td data-label="批次">{number(c.count)}</td>
            <td data-label="输入">{c.accounted<c.count&&average(c.inputs)!=null?'≥ ':''}{number(c.inputs)}</td>
            <td data-label="缓存读取">{number(c.cached)}</td>
            <td data-label="输出">{number(c.tokens)}</td>
            <td className="token-total" data-label="总 tokens">{number(weeklyTokens(c))}</td>
            <td data-label="API 等值"><Fee row={daily?{usd:average(c.usd),partial:c.partial||c.priced<c.count}:c}/>
              {c.priced<c.count?<span className="warning">{count(c.count-c.priced)} 批未计价</span>:
                !!c.partial&&<span className="warning">部分记录</span>}</td>
          </tr>
        })}</tbody>
      </table>
      <p className="quota-hint">回报后若继续使用，实际剩余可能更少。{daily&&'批次、用量和费用按有记录的本地日期数平均。'}
        汇总本机与远程已读批次。输入已含缓存，总量为输入加输出。≥ 表示下限。时长按回报推算。导出保留整期总量。</p></>}
  </section>
}

const versions=[...editions.values()].reverse()

function SampleRates({period,mode,change,disabled}){
  return <>
    <label className="rate-picker">样本费率
      <select aria-label="样本费率" value={mode} onChange={event=>change(event.target.value)} disabled={disabled}>
        <option value="current">按现价 · {currentEdition.id}</option>
        <option value="history">按当时费率</option>
        {versions.slice(1).map(e=><option key={e.id} value={e.id}>统一按 {e.id} 版</option>)}
      </select>
    </label>
    {!disabled&&mode!=='current'&&<p className="quota-hint">
      {mode==='history'?'按侦探姬采用各版费率的时间逐批计算。早于首版的用量不估价。':'所有样本按所选版本重新计价。'}
      剩余额度始终按现价预测，历史记录保持不变。</p>}
    {!disabled&&mode==='history'&&period.length>0&&<ul className="rate-batches" aria-label="各版费率的样本金额">
      {rateBreakdown(period).map(r=><li key={r.id??'unknown'}>
        <span>{editions.has(r.id)?r.id+' 版':'缺少历史费率'}</span>
        <span>{count(r.count)} 批</span><span>{formatUSD(r.usd)}</span><span>{decimal(r.credits)} 积分</span>
      </li>)}
    </ul>}
  </>
}

function ProjectionTable({period,budget,mode}) {
  const rows=project(period,budget,mode)
  return <table className="projections">
    <thead><tr>{['假设全部使用','预计可跑批次','预计可输出 tokens','剩余 API 等值','样本 API 等值','样本积分'].map(x=>
      <th key={x} scope="col">{x}</th>)}</tr></thead>
    <tbody>{rows.map(r=><tr key={r.model}>
      <td>{r.model}</td>
      <td data-label="预计批次" className="expected">{count(r.batches)}</td>
      <td data-label="预计输出 tokens" className="good">{count(r.remainingOutput)}</td>
      <td data-label="剩余 API 等值">{usd(r.remainingUsd)}</td>
      <td data-label="样本 API 等值">{usd(r.usd)}</td>
      <td data-label="样本积分">{decimal(r.credits)}</td>
    </tr>)}</tbody>
  </table>
}

function Method({meter}) {
  const [selection,select]=useState(currentEdition.id)
  const version=editions.get(selection)
  return <details className="quota-method">
    <summary>换算方法与费率</summary>
    {meter?.delta>0 && <p>从 {timestamp(meter.start)} 到 {timestamp(meter.end)} 共记录 {count(meter.total)} 批，
      其中远程 {count(meter.remoteCount??0)} 批。
      {windowName(meter.minutes)}额度用量增加 {decimal(meter.delta)} 个百分点。用这段记录的标准积分除以增加的百分点，再乘剩余百分点。
      多个窗口同时生效时取较低的估值。</p>}
    <p>样本列按所选时段的工作量重新计价。本机和已确认同账号的远程会话合并统计，同一响应只计一次。
      额度比例与额外积分取自本机回报，不随设备数量增加。</p>
    <p>每个模型都沿用所选时段的每批输入、缓存和输出比例。可用批次约等于预算除以每批平均积分。
      一条消息可触发多批请求。假设任务规模和缓存命中情况不变，实际结果会受其他设备、共享用量、速度模式和重置影响。</p>
    <p>在短上下文标准价格下，表中模型的积分与 API 单价比例相同，所以剩余 API 等值可能相同。
      模型越便宜，同一份额度可支持的批数和输出量越多。套餐和积分无法转成 API 余额。</p>
    <label className="rate-picker">查看费率版本
      <select aria-label="查看费率版本" value={selection} onChange={event=>select(event.target.value)}>
        {versions.map(e=><option key={e.id} value={e.id}>{e.id}</option>)}
      </select>
    </label>
    <p>侦探姬从本地时间 {localDate(version.start)} 起采用这版费率。官方调价时间可能不同。</p>
    <p>按请求模型和标准速度估算。输入已含缓存，输出已含推理。单批输入超过 {count(version.standardLimit)} tokens 时整批套用长上下文 API 价格。
      API 写入按 30 分钟计价，订阅积分对写入按普通输入计。未计工具费或优惠。API 等值仅用于对比。</p>
    <p>每百万 tokens 的费率按普通输入、缓存读取、输出、30 分钟写入排列。价格核对日期为 {version.checked}。
      <a href={sources.credits} target="_blank" rel="noreferrer">Codex 积分</a>
      <a href={sources.api} target="_blank" rel="noreferrer">API 定价</a></p>
    <div className="rate-list">{Object.entries(version.models).map(([model,r])=><div key={model}>
      <b>{model}</b><span>积分 {r.credits.join(' / ')}</span>
      <span>短上下文 $ {r.short.join(' / ')}</span>
      <span>长上下文 $ {r.long.join(' / ')}</span>
    </div>)}</div>
  </details>
}

export function QuotaView({data,live,failed,children,now,prefs,rateMode,setRateMode}) {
  const [source,setSource]=useState('included')
  const {period=[],report,remoteCount=0,unverified=0,remoteIncomplete}=data.quota??{}
  const incompatible=data.quota?.tariff!==currentEdition.id
  const actual=costs(period,null,rateMode)
  const budget=budgets(report)[source]
  const stale=failed || (report && live && data.synced-report.at>900)
  const missing=data.total.count-actual.count
  const issue=failed?'历史同步中断，暂不换算':budget.reason
  return <section className="quota-view" aria-label="订阅额度与模型换算">
    <Meters {...{report,stale,live,now,prefs}}/>
    {children}
    {report?.since && <p className="quota-hint">检测到账号变化，仅使用 {timestamp(report.since)} 起的当前账号样本。</p>}
    {stale && !failed && <p className="notice">额度已超过 15 分钟没有更新，以下估算按上次回报计算。</p>}
    <SampleRates period={period} mode={rateMode} change={setRateMode} disabled={incompatible}/>
    {incompatible&&<p className="notice" role="alert">费率版本不一致，已暂停换算。请重新打开最新版侦探姬。</p>}
    <div className="usage-profile">
      <span><b>样本 {count(actual.count)} 批</b>（本机 {count(actual.count-remoteCount)}，远程 {count(remoteCount)}）</span>
      <span>普通输入 {count(actual.inputs-actual.cached)}</span>
      <span>缓存输入 {count(actual.cached)}</span>
      <span>输出 {count(actual.output)}</span>
      <span>样本按请求模型折算 <b>{incompatible?'—':formatUSD(actual.usd)}</b></span>
    </div>
    {unverified>0 && <p className="notice">{count(unverified)} 批远程记录暂时无法确认账号，未纳入样本。</p>}
    {(remoteIncomplete||data.skipped>0) && <p className="notice">所选时段有{remoteIncomplete?'远程':''}记录未同步完整，样本仅含已读取的用量。</p>}
    {missing>0 && <p className="notice">{count(missing)} 批用量缺少完整计数，未纳入样本。</p>}
    {!incompatible&&<>
    {!!actual.unpriced && <p className="notice">{count(actual.unpriced)} 批用量缺少对应费率，暂不显示样本总价。</p>}
    {data.quota?.creditStart>0&&<p className="quota-hint">积分费率有变，套餐估算仅使用 {localDate(data.quota.creditStart)} 起的样本。</p>}
    <div className="projection-heading">
      <h3>剩余额度预测</h3>
      <Segments label="换算来源" value={source} onChange={setSource}
        options={[[ 'included','套餐剩余' ],['extra','额外积分']]}/>
    </div>
    <p className="quota-hint">{issue??(source==='included'?'套餐剩余约 '+count(Math.round(budget.value))+' 积分等值':'按上次回报的额外积分计算')}
      <span>{issue?'。样本列仅用于比较历史用量的费用。':' · 标准速度 · 各行共享同一份额度，不能相加 · API 等值仅供对比'}</span></p>
    {actual.count?<ProjectionTable period={period} budget={issue?null:budget.value} mode={rateMode}/>:
      <div className="quota-empty">所选时段暂无可换算的用量，请切换时段</div>}
    <Method meter={budget.meter}/>
    </>}
  </section>
}
