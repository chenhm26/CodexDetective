import { useEffect, useRef, useState } from 'react'
import { Progressbar } from 'framework7-react'
import 'framework7/components/progressbar/css'
import { ChevronDown, ChevronRight, Info, Laptop, RefreshCw, Search, Trophy } from 'lucide-react'
import { Segments } from './Controls.jsx'
import { Dialog } from './Dialog.jsx'
import { clock, count, formatSpeed, peakModelText, sessionLabel } from './sessions.mjs'
import './leaderboard.css'

const speedText=score=>formatSpeed(score/10)
const date=new Intl.DateTimeFormat('zh-CN',{year:'numeric',month:'short',day:'numeric'})
const stamp=at=>date.format(at*1000)+' '+clock(at)
export const peakHint=peak=>peak?'本会话最高 '+speedText(peak.speed)+' tok/s · '+peakModelText(peak.model)+' · '+stamp(peak.at):''

export function PeakButton({peaks,open,mini=false,disabled=false,task}){
  const score=task?task.speed:peaks.speed
  const labels=task?[]:[
    peaks.speed&&['合计最高',speedText(peaks.speed),'tok/s'],
    peaks.single&&['单会话最高',speedText(peaks.single),'tok/s',peakModelText(peaks.singleModel)],
    peaks.sessions&&['最多',count(peaks.sessions),'个可测']
  ].filter(Boolean)
  const hint=task?peakHint(task):labels.map(parts=>parts.join(' ')).join(' · ')
  return <button className="peak-button" aria-label="查看会话排行榜" disabled={disabled} onClick={open}
    aria-description={hint||undefined} title={(hint?hint+' · ':'')+'查看会话排行榜'}>
    <Trophy aria-hidden="true"/>
    {mini?!!score&&<span>{speedText(score)}</span>:<>
      {labels.map(([label,value,unit,model])=><span key={label} className={unit==='tok/s'?'peak-speed':'peak-count'}>
        {label} <b>{value}</b> <span>{unit}</span>
        {model&&<em> · {peakModelText(peaks.singleModel,true)}</em>}
      </span>)}
      {(peaks.storageError||peaks.singleError)&&<span className="warning">保存失败</span>}
      排行榜<ChevronRight aria-hidden="true"/>
    </>}
  </button>
}

function useLeaderboard(bridge){
  const [reply,setReply]=useState(null)
  const [error,setError]=useState('')
  const [pending,setPending]=useState(false)
  const timeout=useRef(null)
  function send(op){
    if(timeout.current)return
    if(op!=='status')setPending(true)
    function fail(){
      clearTimeout(timeout.current)
      timeout.current=null
      setPending(false)
      setError('桌面窗口未响应，请刷新排行榜。')
    }
    if(op!=='status')timeout.current=setTimeout(fail,5000)
    try{ bridge.postMessage({id:op==='status'?7:6,action:'peaks.control',op}) }
    catch{ fail() }
  }
  useEffect(()=>{
    function receive({data}){
      if(!data?.leaderboard||(data.id===7&&timeout.current))return
      clearTimeout(timeout.current)
      timeout.current=null
      setPending(false)
      setError('')
      setReply(data.leaderboard)
    }
    bridge.addEventListener('message',receive)
    const open=setTimeout(()=>send('refresh'),0)
    // Poll only the native worker's memory. The worker schedules network I/O.
    const poll=setInterval(()=>send('status'),1500)
    return ()=>{
      clearInterval(poll)
      clearTimeout(open)
      clearTimeout(timeout.current)
      timeout.current=null
      bridge.removeEventListener('message',receive)
    }
  },[bridge])
  return {reply,error,pending,send}
}

const families={
  gpt:'GPT',claude:'Claude',gemini:'Gemini',deepseek:'DeepSeek',qwen:'Qwen（通义千问）',
  glm:'GLM',kimi:'Kimi',grok:'Grok',llama:'Llama',mistral:'Mistral',minimax:'MiniMax',doubao:'豆包'
}
const shortDate=new Intl.DateTimeFormat('zh-CN',{month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit'})
const sources={reported:'回包',requested:'请求',selected:'选用'}

function ModelBests({items,query}){
  if(!items.length)return <div className="rank-empty"><Laptop/>本机还没有这个系列的纪录</div>
  const keyword=query.trim().toLowerCase()
  // Search preserves the original positions, including ties.
  let rank=0
  const rows=items.map(({model,speed,at},index)=>{
    if(index===0||items[index-1].speed!==speed)rank=index+1
    if(!model.name.toLowerCase().includes(keyword))return null
    return <tr key={model.name} title={'首次达到 · '+stamp(at)}>
      <td>{rank}</td>
      <td><span>{model.name}</span><small>{sources[model.source]||'来源未记录'} · {shortDate.format(at*1000)}</small></td>
      <td>{speedText(speed)}</td>
    </tr>
  })
  if(!rows.some(Boolean))return <div className="rank-empty"><Search/>没有匹配的本机模型</div>
  return <div className="model-scroll" tabIndex={0} role="region" aria-label="本机模型排名">
    <table className="model-bests" aria-label="本机各模型的单会话纪录">
      <thead><tr><th>名次</th><th>型号与来源</th><th>tok/s</th></tr></thead>
      <tbody>{rows}</tbody>
    </table>
  </div>
}

const periods={all:'历史总榜',day:'日榜',week:'周榜',month:'月榜',quarter:'季榜',year:'年榜',
  'prev-day':'昨日榜','prev-week':'上周榜','prev-month':'上月榜','prev-quarter':'上季榜','prev-year':'去年榜'}

function PeriodPicker({period,send,pending}){
  const options=previous=>Object.entries(periods)
    .filter(([id])=>id!=='all'&&id.startsWith('prev-')===previous)
    .map(([id,label])=><option value={id} key={id}>{label}</option>)
  return <label className="rank-period">
    <span aria-hidden="true">{periods[period]}<ChevronDown/></span>
    <select aria-label="排行周期" value={period} aria-describedby={period!=='all'?'rank-dates':undefined}
      aria-disabled={pending} onChange={event=>send(event.target.value)}>
      <option value="all">历史总榜</option>
      <optgroup label="本期">{options(false)}</optgroup>
      <optgroup label="上一期">{options(true)}</optgroup>
    </select>
  </label>
}

function PeriodDates({start,end}){
  const two=n=>String(n).padStart(2,'0')
  function display(at,utc){
    const d=new Date(at*1000)
    if(utc)return d.toISOString().slice(0,16).replaceAll('-','/').replace('T',' ')
    return d.getFullYear()+'/'+two(d.getMonth()+1)+'/'+two(d.getDate())+' '+two(d.getHours())+':'+two(d.getMinutes())
  }
  return <div id="rank-dates" className="rank-dates" aria-live="polite" title="结束时刻计入下一期">
    {[true,false].map(utc=><span key={String(utc)}><b>{utc?'UTC':'本地'}</b>
      <time dateTime={new Date(start*1000).toISOString()}>{display(start,utc)}</time>
      {' – '}<time dateTime={new Date(end*1000).toISOString()}>{display(end,utc)}</time>
    </span>)}
  </div>
}

function Sharing({reply,mine,single,cannotJoin,pending,send,dated}){
  const [confirm,setConfirm]=useState('')
  const {joined,sharingSingle,sharingModels,sharingPeriods,board,periodError,unsupported}=reply??{}
  const join=useRef(null),leave=useRef(null)
  const askPeriod=dated&&!sharingPeriods
  const offer=single&&sharingSingle&&!sharingModels&&board?.families
  const withdrawing=confirm==='leave'
  const fields='合计速度、可测会话数'+(sharingSingle?'、单会话速度':'')+(sharingModels?'及已授权的系列成绩':'')
  function finish(accept){
    setConfirm('')
    if(accept)send(confirm)
    else requestAnimationFrame(()=>(withdrawing?leave:join).current?.focus())
  }
  if(confirm){
    const explanation={
      joinPeriods:'按同一编号公开日、周、月、季、年榜。将同步最近 7 个 UTC 日（含今天）及今后每天的日期和最高值，包括'+fields+'。可从榜单看出活跃日期。',
      joinModels:'将用同一编号公开所有可识别系列的名称和单会话最高速度，自动同步新纪录。具体型号和别名留在本机。'+(sharingPeriods?'同时同步到周期榜。':''),
      joinAll:'单会话最高速度将同步到历史总榜和已加入的周期榜。',
      leave:'从所有榜单撤下我的成绩？包括历史总榜、周期榜和系列榜。本机纪录会保留。'
    }
    return <div className="peak-share" role="group" aria-label={withdrawing?'撤下成绩':'确认分享范围'} aria-describedby="rank-consent">
      <p id="rank-consent">{explanation[confirm]}</p>
      <div><button className="secondary" autoFocus onClick={()=>finish(false)}>取消</button>
        <button className="primary" disabled={withdrawing?pending:cannotJoin||(confirm==='joinPeriods'&&periodError)}
          onClick={()=>finish(true)}>{withdrawing?'确认撤下':'确认加入'}</button></div>
    </div>
  }
  if(!joined)return <div className="peak-share">
    <p>匿名参榜只同步历史总榜三项最高值和随机凭证。周期榜和系列榜分别确认后再分享。</p>
    <button className="primary" disabled={cannotJoin} onClick={()=>send('joinAll')}>匿名参榜</button>
  </div>
  const scope=sharingPeriods?'总榜和周期榜':'仅历史总榜'
  return <div className="peak-share">
    <p><strong>已匿名参榜{mine?' · #'+mine.number:''}</strong>
      {scope}{sharingModels?' · 含系列':!sharingSingle?' · 合计和会话数':''}</p>
    <div>
      <button className="peak-leave" ref={leave} disabled={pending} onClick={()=>setConfirm('leave')}>退出排行榜</button>
      {askPeriod?!unsupported&&<button className="primary" ref={join} disabled={cannotJoin||periodError}
        onClick={()=>setConfirm('joinPeriods')}>加入周期榜</button>:
        single&&!sharingSingle?<button className="primary" ref={join} disabled={cannotJoin}
          onClick={()=>sharingPeriods?setConfirm('joinAll'):send('joinAll')}>加入单会话榜</button>:
        offer&&<button className="primary" ref={join} disabled={cannotJoin} onClick={()=>setConfirm('joinModels')}>加入系列榜</button>}
    </div>
  </div>
}

function Ranking({results,speed,mine,issue,unsupported}){
  const leader=results?.top[0]?.score
  if(unsupported)return <div className="rank-empty" role="status"><Trophy/>服务暂未提供周期榜，可切回历史总榜</div>
  if(!results)return <div className="rank-empty"><Trophy/>{issue?'暂无公开成绩':'正在读取公开成绩…'}</div>
  if(!results.top.length)return <div className="rank-empty"><Trophy/>还没有人上榜</div>
  return <div className="rank-scroll" tabIndex={0} role="region" aria-label="排行榜前 20 位">
    <table aria-label="公开榜">
      <thead><tr><th>名次</th><th>匿名编号</th><th>{speed?'tok/s':'会话数'}</th></tr></thead>
      <tbody>{results.top.map(row=>{
        const own=mine?.number===row.number
        return <tr key={row.number} data-mine={own||undefined}>
          <td><span className="rank-number" data-rank={row.rank}>{row.rank}</span></td>
          <td><div className="rank-line">
            <span>#{row.number}{own&&<b>我</b>}</span>
            {leader>0&&<Progressbar progress={100*row.score/leader} aria-hidden="true"/>}
          </div></td>
          <td>{speed?speedText(row.score):count(row.score)}</td>
        </tr>
      })}</tbody>
    </table>
  </div>
}

function Personal({metric,score,at,model,fastest,mine,leader,atSpeed}){
  const session=metric==='sessions'
  const single=metric==='single'
  const gap=leader-(mine?.score??score)
  const difference=session?count(Math.abs(gap))+' 个':speedText(Math.abs(gap))+' tok/s'
  return <div className="peak-personal">
    <img src="./detective.png" alt="" width="70" height="70"/>
    <div className="peak-readout">
      <span>本机{session?'最多可测会话':single?'单会话最高':'合计最高'}</span>
      <strong>{score?<>{session?count(score):speedText(score)} <small>{session?'个':'tok/s'}</small></>:'暂无纪录'}</strong>
    </div>
    {at!=null&&<div className="peak-context">
      {single?<div className="peak-model">{peakModelText(model)}</div>:
        <div>{session?'同时可测的会话数':'同时有 '+count(atSpeed)+' 个可测会话'}</div>}
      <div className="peak-date">{stamp(at)}{fastest&&<span> · {sessionLabel(fastest)}</span>}</div>
    </div>}
    {mine&&<div className="peak-place">
      <span className={mine.score===score?'current-rank':''}>{mine.score===score?'我的排名':'上次排名'}</span>
      <strong>第 {count(mine.rank)} 名</strong>
      {gap>0&&<small>距榜首 {difference}</small>}
    </div>}
    {!mine&&!!score&&!!leader&&<div className="peak-place comparison">
      <span>本机对比</span>
      <strong>{gap===0?'与榜首持平':(gap>0?'距榜首 ':'高于榜首 ')+difference}</strong>
    </div>}
  </div>
}

function RankInfo({metric,calendar}){
  return <div className="peak-info">
    <p>{metric==='single'?'各模型按近 60 秒的输出分别计速。系列按名称识别，取该系列的最高速度，具体型号和别名不公开。':
      metric==='speed'?'合计速度为近 60 秒的总输出量除以 60。':'会话数取同一时刻可测的会话总数，速度为零也计入。'}</p>
    <p>只计进行中的本机和远程可测会话，不受监控筛选影响。公开成绩由客户端上报，同分并列。</p>
    {calendar&&<p>按 UTC 零点划分，周一开始新的一周。结束时刻计入下一期。周期榜从新版实际观测时开始记录，不补录历史最高值。离线后最多补交含当天在内的 7 天。</p>}
  </div>
}

export function Leaderboard({peaks:history,bridge,close,rows,following}){
  const [metric,setMetric]=useState(following?'single':'speed')
  const [family,setFamily]=useState('all')
  const [query,setQuery]=useState('')
  const [showInfo,setShowInfo]=useState(false)
  const [local,setLocal]=useState(false)
  const {reply,error,pending,send}=useLeaderboard(bridge)
  const {joined,sharingModels,sharingPeriods,removing,state,checked,period,unsupported}=reply??{}
  const dated=!!period&&period!=='all'
  const peaks=dated?(reply.local??{}):history
  const board=dated&&unsupported?null:reply?.board
  const single=metric==='single'
  const speed=metric!=='sessions'
  const filtered=single&&family!=='all'
  const records=peaks.byModel??[]
  const items=filtered?records.filter(item=>(item.family||'unknown')===family):records
  const fastest=!dated&&single&&!filtered&&rows?.find(row=>row.key===peaks.singleKey)
  const score=filtered?items[0]?.speed:peaks[metric]
  const at=filtered?items[0]?.at:peaks[metric+'At']
  const localOnly=filtered&&family==='unknown'
  const unavailable=filtered&&board&&!board.families
  const results=filtered?board?.families?.[family]:board?.[metric]
  const mine=joined&&(!dated||sharingPeriods)&&(!filtered||sharingModels)&&results?.mine
  const busy=pending||state==='busy'
  const issue=error||reply?.error||state==='offline'
  const cannotJoin=!board||!!issue||busy||removing||history.storageError||history.singleError||reply?.scoreLimit
  const status=error||reply?.error||(removing?
    state==='offline'?'已停止上传，联网后会自动撤榜。':'正在撤下成绩…':
    state==='offline'?'暂时无法刷新排行榜。'+(joined?'新纪录会自动重试。':''):
    !reply||busy?'正在刷新排行榜…':
    state==='waiting'?(joined?'等待同步…':'正在读取排行榜…'):
    dated&&unsupported?'仅显示本机纪录':checked?'更新于 '+clock(checked):'')
  const pair=single&&!localOnly&&!unavailable
  const activeLocal=single&&(!pair||local)
  return <Dialog title="会话排行榜" variant="peak-pane" close={close}
    actions={<>
      {period&&<PeriodPicker {...{period,send,pending}}/>}
      <button className="rank-help" title="排行说明" aria-label="排行说明" aria-expanded={showInfo}
        onClick={()=>setShowInfo(!showInfo)}><Info/></button>
      <div className="peak-controls">
        <Segments label="排行项目" value={metric} onChange={id=>{setMetric(id);setLocal(false)}}
          options={[[ 'speed','合计速度' ],[ 'single','单会话' ],[ 'sessions','可测会话数' ]]}/>
        {single&&<label className="rank-family">
          <select aria-label="模型系列" value={family} onChange={e=>{setFamily(e.target.value);setQuery('');setLocal(false)}}>
            <option value="all">全部系列</option>
            {Object.entries(families).map(([id,name])=><option key={id} value={id}>{id==='qwen'?'Qwen':name}</option>)}
            {(localOnly||records.some(item=>!item.family))&&<option value="unknown">未分类</option>}
          </select>
          <ChevronDown aria-hidden="true"/>
        </label>}
      </div>
      <button className="peak-refresh" title="刷新排行榜" aria-label="刷新排行榜"
        disabled={busy} onClick={()=>send('refresh')}><RefreshCw/></button>
    </>}>
    {dated&&<PeriodDates start={reply.start} end={reply.end}/>}
    {showInfo&&<RankInfo metric={metric} calendar={!!period}/>}
    <Personal {...{metric,score,at,fastest,mine}} leader={results?.top[0]?.score}
      model={filtered?items[0]?.model:peaks.singleModel} atSpeed={peaks.atSpeed}/>
    {!dated&&single&&!filtered&&following?.peak&&following.key!==peaks.singleKey&&<div className="peak-following" title={peakHint(following.peak)}>
      <span>跟随中 · {sessionLabel(following)}</span><strong>最高 {speedText(following.peak.speed)} tok/s</strong>
      <span>{peakModelText(following.peak.model)}</span>
    </div>}
    {(history.storageError||history.singleError)&&<p className="warning" role="alert">无法读写本机{history.singleError?'单会话':''}纪录，当前最高值可能不完整。请检查数据目录权限。</p>}
    {(dated||sharingPeriods)&&reply.periodError&&<p className="warning" role="alert">无法读写本机周期纪录，已暂停上传周期成绩。请检查数据目录和可用空间。</p>}
    {reply?.scoreLimit?<p className="warning" role="alert">历史纪录超出参榜上限，已暂停上传。仍可查看公开榜和退出排行榜。</p>:
      (dated||sharingPeriods)&&reply.periodLimit&&<p className="warning" role="alert">部分日期的成绩超出参榜上限，仅保留在本机。</p>}
    {localOnly&&<p className="rank-note">这些型号暂时无法归类，速度仍计入总榜。</p>}
    {unavailable&&!localOnly&&<p className="rank-note">当前服务只提供总榜。本机仍可按系列查看。</p>}
    {pair&&<div className="rank-switch" role="group" aria-label="榜单视图">
      <button aria-pressed={!local} onClick={()=>setLocal(false)}>公开榜</button>
      <button aria-pressed={local} onClick={()=>setLocal(true)}>本机型号</button>
    </div>}
    <div className="peak-lists" data-pair={pair||undefined} data-local={activeLocal||undefined}>
      {!localOnly&&!unavailable&&<section className="rank-public">
        <div className="rank-heading">
          <h3><Trophy aria-hidden="true"/>公开榜</h3><span>{filtered&&families[family]+' · '}前 20 位</span>
        </div>
        <Ranking key={metric+family+period} results={results??(filtered&&board?.families?{top:[]}:null)}
          {...{speed,mine,issue}} unsupported={dated&&unsupported}/>
      </section>}
      {single&&<section className="rank-local">
        <div className="rank-heading">
          <h3><Laptop aria-hidden="true"/>本机型号</h3>
          {(items.length>5||query)&&<label className="rank-search"><Search aria-hidden="true"/>
            <input type="search" aria-label="搜索本机模型" placeholder="型号或别名"
              value={query} onChange={e=>setQuery(e.target.value)}/></label>}
        </div>
        <ModelBests key={family+period} items={items} query={query}/>
      </section>}
    </div>
    {!localOnly&&<div className="peak-bottom">
      <div role="status" className={issue?'warning':''}>{status}</div>
      <Sharing key={metric+family+period} {...{reply,mine,single,cannotJoin,pending,send,dated}}/>
    </div>}
  </Dialog>
}
