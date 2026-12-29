import { useEffect, useRef, useState } from 'react'
import { ChevronRight, RefreshCw, Trophy } from 'lucide-react'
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

function ModelBests({peaks}){
  const items=peaks.byModel
  if(!items?.length)return null
  if(items.length===1&&items[0].model.name===peaks.singleModel?.name&&items[0].speed===peaks.single)return null
  return <table className="model-bests" aria-label="本机各模型的单会话纪录">
    <thead><tr><th>本机各模型纪录</th><th>最高 tok/s</th></tr></thead>
    <tbody>{items.map(item=><tr key={item.model.name} title={'首次达到 · '+stamp(item.at)}>
      <td>{peakModelText(item.model)}</td><td>{speedText(item.speed)}</td>
    </tr>)}</tbody>
  </table>
}

function Ranking({results,speed,joined}){
  if(!results)return null
  if(!results.top.length)return <p className="peak-empty">还没有人上榜</p>
  return <div className="rank-scroll" tabIndex={0} role="region" aria-label="排行榜前 20 位">
    <table>
      <thead><tr><th>名次</th><th>匿名编号</th><th>{speed?'速度 (tok/s)':'会话数'}</th></tr></thead>
      <tbody>{results.top.map(row=>{
        const mine=joined&&results.mine?.number===row.number
        return <tr key={row.number} data-mine={mine||undefined}>
          <td>{row.rank}</td><td>#{row.number}{mine&&'（我）'}</td>
          <td>{speed?speedText(row.score):count(row.score)}</td>
        </tr>
      })}</tbody>
    </table>
  </div>
}

export function Leaderboard({peaks,bridge,close,rows,following}){
  const [metric,setMetric]=useState(following?'single':'speed')
  const [confirm,setConfirm]=useState(false)
  const {reply,error,pending,send}=useLeaderboard(bridge)
  const {joined,sharingSingle,removing,state,board,checked}=reply??{}
  const single=metric==='single'
  const speed=metric!=='sessions'
  const fastest=single&&rows?.find(row=>row.key===peaks.singleKey)
  const score=peaks[metric],at=peaks[metric+'At']
  const results=board?.[metric]
  const mine=joined&&results?.mine
  const busy=pending||state==='busy'
  const cannotJoin=!board||state==='offline'||busy||removing||!!reply?.error||peaks.storageError||peaks.singleError
  const status=error||reply?.error||(removing?
    state==='offline'?'已停止上传，联网后会自动撤榜。':'正在撤下成绩…':
    state==='offline'?'暂时无法刷新排行榜。'+(joined?'新纪录会自动重试。':''):
    !reply||busy?'正在刷新排行榜…':
    state==='waiting'?(joined?'等待同步…':'正在读取排行榜…'):
    checked?'更新于 '+clock(checked):'')
  return <Dialog title="会话排行榜" variant="peak-pane" close={close}
    actions={<button className="peak-refresh" title="刷新排行榜" aria-label="刷新排行榜"
      disabled={busy} onClick={()=>send('refresh')}><RefreshCw/></button>}>
    <Segments label="排行项目" value={metric} onChange={setMetric}
      options={[[ 'speed','合计速度' ],[ 'single','单会话' ],[ 'sessions','可测会话数' ]]}/>
    <div className="peak-personal">
      <div><span>本机{single?'单会话最高速度':speed?'合计最高速度':'最多可测会话'}</span>
        <strong>{score?(speed?speedText(score)+' tok/s':count(score)+' 个'):'暂无纪录'}</strong>
      </div>
      {mine&&<div><span>{mine.score===score?'我的排名':'上次排名'}</span><strong>第 {count(mine.rank)} 名</strong></div>}
    </div>
    {single&&!!score&&<div className="peak-model">{peakModelText(peaks.singleModel)}</div>}
    {at!=null&&<div className="peak-date">{stamp(at)}
      {metric==='speed'&&' · 当时有 '+count(peaks.atSpeed)+' 个可测会话'}
      {fastest&&<span title={sessionLabel(fastest)}> · {sessionLabel(fastest)}</span>}</div>}
    {single&&following?.peak&&following.key!==peaks.singleKey&&<div className="peak-following" title={peakHint(following.peak)}>
      <span>跟随中 · {sessionLabel(following)}</span><strong>最高 {speedText(following.peak.speed)} tok/s</strong>
      <div>{peakModelText(following.peak.model)}</div>
    </div>}
    {(peaks.storageError||peaks.singleError)&&<p className="warning" role="alert">无法读写本机{peaks.singleError?'单会话':''}纪录，当前最高值可能不完整。请检查数据目录权限。</p>}
    {single&&<ModelBests peaks={peaks}/>}
    {single?<p>每条进行中的会话按近 60 秒的输出计速。切换模型时，各模型只计自己的输出。模型信息仅保存在本机。</p>:
      <p>{speed?'近 60 秒的总输出量除以 60。':'统计同一时刻可测的会话，速度为零也计入。'}仅计进行中的本机和远程可测会话，不受筛选影响。</p>}
    <div className="peak-share">
      {confirm?<><p>从全部榜单撤下我的成绩？本机纪录会保留。</p>
        <div><button className="secondary" onClick={()=>setConfirm(false)}>取消</button>
          <button className="primary" disabled={pending} onClick={()=>{setConfirm(false);send('leave')}}>确认撤下</button></div></>:
        joined&&single&&!sharingSingle?<><p>你已加入另外两项排行。加入单会话榜后，仅额外同步一个最高速度值。</p>
          <button className="primary" disabled={cannotJoin} onClick={()=>send('joinAll')}>加入单会话榜</button></>:
        joined?<><p>已匿名参榜{mine?' · #'+mine.number:''}。{sharingSingle?'新纪录自动同步。':'仅同步合计速度和可测会话数。'}</p>
          <button className="secondary" disabled={pending} onClick={()=>setConfirm(true)}>退出排行榜</button></>:
        <><p>参榜后同步合计速度、单会话速度和可测会话数的最高值及随机凭证。榜上只显示编号和成绩，逐条纪录留在本机。</p>
          <button className="primary" disabled={cannotJoin} onClick={()=>send('joinAll')}>匿名参榜</button></>}
    </div>
    <div className="rank-heading"><h3>前 20 位</h3>
      <span role="status" className={error||reply?.error||state==='offline'?'warning':''}>{status}</span></div>
    <Ranking key={metric} {...{results,speed,joined}}/>
    <p className="rank-note">成绩由客户端上报，同分并列。</p>
  </Dialog>
}
