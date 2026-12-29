import { CalendarClock, ChevronDown, History, Radar, Timer } from 'lucide-react'
import { dayLabel } from './history.mjs'
import { clock } from './sessions.mjs'
import { eventLabel, exampleResets, resetSummary } from './resets.mjs'
import './reset-timeline.css'

const stamp=at=>dayLabel(new Date(at*1000)).slice(5)+' '+clock(at).slice(0,5)

function EventText({event}) {
  const parts=eventLabel(event,stamp).split(/(\d{2}-\d{2})/)
  return <span>{parts.map((part,index)=>index%2?<bdi key={index}>{part}</bdi>:part)}</span>
}

export function ResetTimeline({feed,report,live,now,stale}) {
  const data=live?feed:exampleResets(report.at)
  if(!data) return null
  const info=resetSummary(data,report?.plan,stamp)
  const week=report?.windows.find(w=>w.minutes===10080 && !w.expired && w.reset>now)
  const tone=info.announced?'announced':info.badge?'estimated':'quiet'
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
          <div className="reset-label"><strong>{info.label}</strong>{info.badge&&<span>{info.badge}</span>}</div>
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
            <EventText event={event}/>
          </li>
        )}
      </ol>}
      <p>{data.forecast?.type==='day'
        ?'「今天」和「明天」按消息发布时的美西日期推算。实际到账以账号回报为准。'
        :'仅在两次预告相隔 24 小时且有执行信号时，推测下一次关注时间。'}预测不影响额度，也不会使用重置卡。</p>
    </details>
  </section>
}
