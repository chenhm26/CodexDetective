import { CalendarClock, ChevronDown, History, Radar, Timer } from 'lucide-react'
import { dayLabel } from './history.mjs'
import { clock } from './sessions.mjs'
import { eventLabel, exampleResets, resetSummary } from './resets.mjs'
import './reset-timeline.css'

const stamp=at=>dayLabel(new Date(at*1000)).slice(5)+' '+clock(at).slice(0,5)

function DatedText({text}) {
  const parts=text.split(/(\d{2}-\d{2}(?: \d{2}:\d{2})?|\d{2}:\d{2})/)
  return parts.map((part,index)=>index%2?<bdi key={index}>{part}</bdi>:part)
}

export function ResetTimeline({feed,report,live,now,stale}) {
  const data=live?feed:report&&exampleResets(report.at)
  if(!data) return null
  const info=resetSummary(data,report?.plan,stamp)
  const week=report?.windows.find(w=>w.minutes===10080 && !w.expired && w.reset>now)
  const precise=info.announced&&!info.estimated&&!info.referenceDays
  const tone=precise?'announced':info.badge?'estimated':'quiet'
  const checked=data.checked?stamp(data.checked):null
  const timezone=Intl.DateTimeFormat().resolvedOptions().timeZone
  return <section className={'reset-timeline '+tone} aria-label="重置预测">
    <div className="reset-track">
      <div className="reset-source">
        <Radar aria-hidden="true"/>
        <div><h3>重置预测</h3>
          <small title={checked&&'最近同步于 '+checked}>{!live?'离线示例':checked?
            (data.state==='ok'?clock(data.checked).slice(0,5)+' 更新':'上次 '+checked):'自动同步'}</small>
        </div>
      </div>
      <div className="reset-week">
        <CalendarClock aria-hidden="true"/>
        <div><strong>{week?stamp(week.reset):'待回报'}</strong>
          <small>常规周重置 · {week?(stale?'上次回报':'账号回报'):'暂无时间'}</small>
        </div>
      </div>
      <div className="reset-milestone">
        <Timer aria-hidden="true"/>
        <div>
          <div className="reset-label">
            <strong><DatedText text={info.label}/></strong>
            {info.badge&&<span>{info.badge}</span>}
          </div>
          <small>{info.reason}{info.badge&&' · 尚未确认到账'}</small>
        </div>
      </div>
    </div>
    <details className="reset-evidence">
      <summary><span>查看依据</span><span>收起依据</span><ChevronDown aria-hidden="true"/></summary>
      <div className="reset-meta">
        <b><History aria-hidden="true"/>近期重置记录</b>
        <span>{live?'每 10 分钟更新':'以下为演示数据'}</span>
        {live&&checked&&<span>最近更新于 {checked}</span>}
        <span>本机时间 · {timezone}</span>
      </div>
      {data.events.length>0&&<ol>
        {data.events.map((event,index)=>
          <li key={event.at+'-'+index}>
            <time dateTime={new Date(event.at*1000).toISOString()}>{stamp(event.at)}</time>
            <span><DatedText text={eventLabel(event,stamp)}/></span>
          </li>
        )}
      </ol>}
      {info.estimated&&<p>GPT-6.3 Astra 对照近期公开的重置记录估算时段，区分预告、实际执行和消息发布时间。到账以账号回报为准。</p>}
      {info.referenceDays&&<p>AI 未给出可靠时段。历史参考取自近期 {info.referenceDays} 天的公开执行信号。有明确执行时间时优先采用，否则按消息发布时间计算。实际到账以账号回报为准。</p>}
      <p>
        {data.forecast?.type==='day'&&'预告只给出美西日期，具体时刻待定。上方时间均按本机时区显示。'}
        {data.forecast?.type==='pattern'&&'两次预告相隔 24 小时，执行信号只支持往后推测一次。'}
        {data.forecast?.type==='signal'&&'本次执行信号不能保证次日会再次重置。'}
        预测不影响额度，也不会使用重置卡。
      </p>
    </details>
  </section>
}
