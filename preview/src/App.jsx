import { memo, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { ArrowRight, ChevronRight, CircleHelp, Maximize2, Minimize2, Pause, PictureInPicture2, Play, ScanSearch, Search, Star, Rows3, Gauge, Settings } from 'lucide-react'
import { Segments, initialAppearance, useAppearance } from './Controls.jsx'
import { Audit, Instrument, TaskName } from './Instrument.jsx'
import { MiniPreview, MiniView } from './MiniView.jsx'
import { Leaderboard, PeakButton, peakHint } from './Leaderboard.jsx'
import { ClosePrompt, WindowControls, WindowResize } from './WindowControls.jsx'
import { Navigation, useReducedMotion } from './MotionUI.jsx'
import { clock, count, demoData, displayedTask, emptyResults, findSessions, formatSpeed, isRemote, routeDescription, routeLabel,
  labelState, peakModelText, pickRows, refreshTable, remoteHint, remoteSpeedHelp, sessionLabel, speedSummary, sshHint, sshLabel, taskDetail, taskIdentity } from './sessions.mjs'

import { mergeSessions, readLocal } from './local.mjs'
import { desktopBridge, versionLabel } from './desktop.mjs'
import { AlertBanner, AlertButton, AlertPanel, useAlerts } from './Alerts.jsx'
import { HeaderSun } from './WeekSun.jsx'
import { HistoryView } from './History.jsx'
import { Fee } from './Fee.jsx'
import { dayLabel, historyEntry } from './history.mjs'
import { Dialog } from './Dialog.jsx'
import { captureLabel, RemoteSpeedGuide } from './CaptureGuide.jsx'
import { CommonIssues } from './CommonIssues.jsx'
import { Subscription } from './Subscription.jsx'
import { QuotaLink } from './Quota.jsx'
import { useTools } from './useTools.js'
import { SoftwareUpdate, Toolbox, ToolButtons } from './Toolbox.jsx'

const live = document.getElementById('root').dataset.live === '1'
const desktop = desktopBridge(window,document.getElementById('root').dataset)
const framed = desktop && document.getElementById('root').dataset.frame === '1'
const tabs = ['实时监控','请求明细','统计分析','异常记录','订阅额度']
if(desktop?.addEventListener)tabs.push('常见问题')
const allSessions = {query:'',onlyPins:false,device:''}

function useSessions(range) {
  const [table, setTable] = useState({rows:[],selected:null})
  useEffect(() => {
    const controller = new AbortController()
    const {signal} = controller
    let timer, previous
    async function load() {
      try {
        let data
        if (live) {
          const snapshot = await readLocal('/sessions/' + (range === '24' ? '24' : '1'),signal,previous?.revision)
          data = mergeSessions(previous,snapshot)
          previous = data
        } else {
          data = demoData(range,true)
        }
        if (signal.aborted) return
        const rows = pickRows(data.rows, range)
        setTable(prev => {
          const key = prev.selected?.key ?? (live ? null : rows[0]?.key)
          return {...data, allRows:data.rows, ...refreshTable(rows,prev.rows,key), range, failed:false}
        })
      } catch (error) {
        if (signal.aborted) return
        previous = null
        console.error(error)
        setTable(prev => ({...prev,failed:true}))
      }
      if (live && !signal.aborted) timer = setTimeout(load,1000)
    }
    load()
    return () => { controller.abort(); clearTimeout(timer) }
  },[range])

  function select(key) {
    setTable(prev => ({...prev,selected:prev.allRows?.find(row=>row.key===key) ?? prev.selected}))
  }
  return [table,select]
}

function Header({table,paused,setPaused,tab,setTab,historyState,tools,center,controls,previewMini}) {
  const [full,setFull] = useState(false)
  useEffect(()=>{
    function update(){setFull(!!document.fullscreenElement)}
    document.addEventListener('fullscreenchange',update)
    return ()=>document.removeEventListener('fullscreenchange',update)
  },[])
  const disconnected = tab===0 ? table.failed : tab!==5&&historyState==='error'
  const status = tab===5 ? '仅本机' : !live ? '离线示例' : disconnected ? '已断开 · 重连中' :
    tab!==0 ? (historyState==='sync'?'正在补读':'历史同步') :
    !table.time ? '正在连接' : '实时更新'
  const motion = paused ? '播放角色动画' : '暂停角色动画'
  const expand = full ? '退出全屏' : '全屏'
  const miniLabel = tools.desktop?'打开悬浮窗':'预览悬浮窗'
  const captureStatus = live && (tools.active || tools.phase!=='idle') && captureLabel(tools)
  return <>
    <header>
      <h1 title={'Codex 侦探姬 '+versionLabel()+' · 非官方会话监控工具'}>
        <img width="42" height="42" alt="" src="./detective.png"/><span>Codex 侦探姬</span>
      </h1>
      <h2 className="page-heading">{tabs[tab]}</h2>
      <div className={'connection'+(!live?' sample':disconnected?' error':'')} role="status">
        {status}
        {captureStatus&&<span className="capture-status">{captureStatus}</span>}
      </div>
      {center.weekReset&&<HeaderSun reset={center.weekReset}/>}
      <div className="header-actions" role="group" aria-label="常用操作">
        <AlertButton center={center}/>
        {live && <ToolButtons tools={tools}/>}
        {(tools.desktop||!live) && <button className="mini-button" aria-label={miniLabel}
          title={full?'请先退出全屏再'+miniLabel:miniLabel} disabled={full||!!tools.busy}
          onClick={tools.desktop?()=>tools.send('compact',{enabled:true}):previewMini}>
          <PictureInPicture2/></button>}
        <button aria-label={motion} title={motion} onClick={()=>setPaused(!paused)}>
          {paused?<Play/>:<Pause/>}
        </button>
        {document.fullscreenEnabled && <button aria-label={expand} title={expand}
          onClick={()=>full ? document.exitFullscreen() : document.documentElement.requestFullscreen()}>
          {full?<Minimize2/>:<Maximize2/>}
        </button>}
      </div>
      {controls}
    </header>
    <Navigation {...{tabs,tab,setTab}} attention={!!center.account?.item||center.risks.length>0||center.current.some(e=>e.kind==='compact')}>
      {!table.failed && <QuotaLink table={table} prefs={center.prefs} open={()=>setTab(4)}/>}
      <button className="preferences" onClick={()=>center.setOpen('settings')}>
        <Settings aria-hidden="true"/>偏好设置
      </button>
    </Navigation>
  </>
}

function Report({s}) {
  return <>
    <td title={s.requested}>{s.requested}</td>
    <td title={[s.reported,s.source].filter(Boolean).join(' · ')}><ArrowRight aria-label="回包模型" className="model-arrow"/>{s.reported}</td>
    <td>{isRemote(s)&&s.minute_tokens==null?'—':
      <div className="audit" title={s.source}><Audit status={s.status}/>{s.status}</div>}</td>
  </>
}

// Unchanged rows keep their object identity across polls. Elapsed text may
// still change without a new batch, so it is passed separately.
const SessionCells=memo(function SessionCells({s,selected,pinned,label,detail,dense,failed,helpLabel}) {
  const remote=isRemote(s)
  const missing=remote?s.minute_tokens==null:s.rate==null
  const sourceHint=failed?'等待重连':remoteHint(s,helpLabel)
  return <>
    <td title={[sessionLabel(s),s.project,routeLabel(s),'会话设置 '+s.model,detail].filter(Boolean).join(' · ')}>
      <div className="session-title">
        <button className="favorite" aria-label={'收藏 '+s.name} aria-pressed={pinned}
          title={pinned?'取消收藏':'收藏并排在前面'}><Star/></button>
        <button className="session-name" aria-pressed={selected} aria-label={remote?s.device+' '+s.name:s.name}>
          <span className="row-name">{remote&&<span className="device-mark">{s.device}</span>}<TaskName name={s.name}/></span>
          {(s.project||s.route==='custom')&&<span className="project-name">
            {[s.route==='custom'&&routeLabel(s),s.project].filter(Boolean).join(' · ')}</span>}
        </button>
      </div>
    </td>
    <td className="speed" data-missing={missing||undefined} title={sourceHint}>
      {failed?'—':formatSpeed(s.rate)}{!failed&&!missing&&<small> tok/s</small>}
      {s.peak&&<span className="session-peak" title={peakHint(s.peak)}>最高 {formatSpeed(s.peak.speed/10)}</span>}
    </td>
    <td><small>上批 </small>{formatSpeed(s.batch)}</td>
    <td className="with-cost" title="本轮输出及整轮 API 等值"><small>输出 </small>{count(s.total)}
      {!missing&&<Fee compact row={{usd:s.turn_usd,partial:s.turn_partial}}/>}</td>
    <td title={s.model}>{s.model}</td><Report s={s}/>
    <td title={detail}>{clock(s.at)}</td>
    <td title={sourceHint||detail} className={failed||s.activity==='approval'?'warning':label==='有更新'?'good':'muted'}>
      {helpLabel?<button className="speed-help" aria-haspopup="dialog"
        aria-label={'未计速，查看原因 · '+sessionLabel(s)} title={helpLabel+' · 查看原因和处理方法'}>
        {label}<CircleHelp aria-hidden="true"/></button>:<>
        <span className={dense?'state-detail':'state-label'}>{dense?detail:label}</span>
        <ChevronRight aria-hidden="true" className="row-disclosure"/></>}</td>
  </>
})

function SessionTable({table,select,pins,togglePin,dense,showHelp}) {
  const headers=['会话','近 60 秒','上批速度','输出 / API 估值','会话设置','请求模型','回包模型','核对结果','上批回报','状态']
  return <table className={'sessions'+(table.failed?' stale':'')}>
    <thead><tr>{headers.map((h,i)=><th key={h}>{h}{(i===1||i===2)&&<small> tok/s</small>}</th>)}</tr></thead>
    <tbody>{table.rows.map(s=>{
      const label = labelState(s,table.time,table.failed)
      const selected=table.selected?.key===s.key
      const pinned=pins.includes(s.key)
      const detail=taskDetail(s,table.time,table.failed)
      const help=remoteSpeedHelp(s,table.ssh,table.failed)
      return <tr key={s.key} data-selected={selected} data-remote={isRemote(s)||undefined} onClick={event=>{
        if(event.target.closest('.favorite')) return togglePin(s.key)
        if(event.target.closest('.speed-help')) return showHelp(s.key,event.currentTarget)
        event.currentTarget.querySelector('.session-name').focus({preventScroll:true})
        select(s.key)
      }}>
        <SessionCells {...{s,selected,pinned,label,detail,dense}} failed={table.failed} helpLabel={help?.label}/>
      </tr>
    })}</tbody>
  </table>
}

function SpeedBreakdown({rows,speeds}) {
  const remote=rows.filter(isRemote)
  if(!remote.length) return null
  const measured=speedSummary(remote)
  const local=speedSummary(rows.filter(s=>!isRemote(s)))
  const missing=remote.length-measured.count
  return <div className="speed-breakdown" aria-label="近 60 秒速度合计"
    title="合计本机和远程会话近 60 秒的实测输出，无计数的会话不计入合计。">
    {local.count>0&&<span>本机 <b>{formatSpeed(local.total)}</b></span>}
    <span>远程 <b>{formatSpeed(measured.total)}</b>{!local.count&&' tok/s'}</span>
    {local.count>0&&<span>合计 <b className="good">{formatSpeed(speeds.total)}</b> tok/s</span>}
    {missing>0&&<span className="missing-speed">{missing} 个远程未计速</span>}
  </div>
}

function DeviceFilter({rows,device,change}) {
  const devices=new Set(rows?.filter(isRemote).map(s=>s.device).filter(Boolean))
  if(!devices.size&&!device) return null
  // Keep a disconnected device selected until the user explicitly changes it.
  if(device&&device!=='local'&&device!=='remote') devices.add(device)
  return <select aria-label="按设备筛选" title="按设备筛选" value={device}
    data-active={!!device} onChange={e=>change(e.target.value)}>
    <option value="">全部设备</option>
    <option value="local">仅本机</option>
    <option value="remote">仅远程</option>
    {[...devices].sort().map(name=><option key={name} value={name}>{name}</option>)}
  </select>
}

function useSessionSearch(listRef,query,clear) {
  const search=useRef(null)
  useEffect(()=>{
    function focusSearch(e){
      if(e.isComposing||e.defaultPrevented||e.shiftKey||e.altKey||!(e.ctrlKey||e.metaKey)||
          e.key.toLowerCase()!=='f'||document.querySelector('dialog[open]')) return
      e.preventDefault()
      search.current.focus()
      search.current.select()
    }
    window.addEventListener('keydown',focusSearch)
    return ()=>window.removeEventListener('keydown',focusSearch)
  },[])
  function navigate(e){
    if(e.nativeEvent.isComposing||e.altKey||e.ctrlKey||e.metaKey||e.shiftKey) return
    const input=e.target===search.current
    if(!input&&!e.target.matches('.sessions .session-name')) return
    if(e.key==='Escape'){
      if(input&&query) clear()
      if(!input) search.current.focus()
      e.preventDefault()
      return
    }
    if(!['ArrowDown','ArrowUp'].includes(e.key)&&!(input&&e.key==='Enter')) return
    const buttons=Array.from(listRef.current.querySelectorAll('.session-name'))
    if(!buttons.length) return
    e.preventDefault()
    const next=e.key==='ArrowUp'?-1:1
    const index=input?(next===-1?buttons.length-1:0):buttons.indexOf(e.target)+next
    if(index<0) return search.current.focus()
    const button=buttons[index]
    if(!button) return
    button.focus({preventScroll:true})
    button.scrollIntoView({block:'nearest',inline:'nearest'})
    if(e.key==='Enter') button.click()
  }
  return {search,navigate}
}

function SessionStatus({detail,time,failed,ssh}) {
  if(!detail) return <p>该任务已离开监控范围。</p>
  const help=remoteSpeedHelp(detail,ssh,failed)
  const title=<h3>{sessionLabel(detail)}</h3>
  if(help) return <>{title}<RemoteSpeedGuide help={help} bridge={desktop}/></>
  return <>
    {title}
    <p>{taskDetail(detail,time,failed)} · {isRemote(detail)?detail.device:'本机会话'} · {routeLabel(detail)}</p>
    <dl>{[['近 60 秒',failed?'等待重连':detail.rate==null?'—':formatSpeed(detail.rate)+' tok/s'],
      ...(detail.peak?[['本会话最高',formatSpeed(detail.peak.speed/10)+' tok/s'],
        ['纪录模型',peakModelText(detail.peak.model)],
        ['首次达到',new Date(detail.peak.at*1000).toLocaleString('zh-CN')]]:[]),
      ['上批速度',detail.batch==null?'—':formatSpeed(detail.batch)+' tok/s'],
      ['上批回报',clock(detail.at)],['会话设置',detail.model],['请求模型',detail.requested],['回包模型',detail.reported],
      ['核对结果',detail.status],['渠道依据',routeDescription(detail)],
      ['本轮输出',detail.total==null?'—':count(detail.total)+' tokens'],['API 估值',<Fee row={{usd:detail.turn_usd,partial:detail.turn_partial}}/>]].map(
        ([label,value])=><div key={label}><dt>{label}</dt><dd>{value||'—'}</dd></div>)}</dl>
    <p>{failed?'等待重连':remoteHint(detail)||'API 等值仅供比较。实际扣款请查看服务商账单。'}</p>
  </>
}

function LiveView({table,paused,range,setRange,select,combined,setCombined,tools,filters,setFilters,center,dense,jump,
  listRef,reveal,goBack,banner,openPeaks}) {
  const [detailKey,setDetailKey]=useState(null)
  const {prefs,updatePrefs}=center
  const {rows,selected,time,failed,skipped}=table
  const detail=detailKey&&table.allRows?.find(s=>s.key===detailKey)
  function inspect(key){
    select(key)
    if(dense||matchMedia('(max-width: 740px)').matches) setDetailKey(key)
  }
  const loading=table.range!==range
  const speedHelp=remoteSpeedHelp(selected,table.ssh,failed||loading)
  const hasUnknown=table.allRows?.some(s=>isRemote(s)&&s.finished==null)
  const {query,onlyPins,device}=filters
  const {pins}=prefs
  const filtered=table.filtered
  const empty=emptyResults(filters,pins,range)
  function changeFilter(patch){
    listRef.current.scrollTop=0
    setFilters({...filters,...patch})
  }
  const {search,navigate}=useSessionSearch(listRef,query,()=>changeFilter({query:''}))
  const helpFallback=useRef(null)
  function showHelp(key,row){
    // A new count can remove the trigger while its dialog is open.
    helpFallback.current=row?.querySelector('.session-name')??search.current
    setDetailKey(key)
  }
  useLayoutEffect(()=>{
    if(detailKey||!helpFallback.current) return
    const button=helpFallback.current.isConnected?helpFallback.current:search.current
    if(document.activeElement===document.body) button?.focus({preventScroll:true})
    helpFallback.current=null
  },[detailKey])
  const held=!combined&&selected&&!rows.some(s=>s.key===selected.key)&&!loading
  const recovery=useRef(null)
  const listFocused=useRef(false)
  useLayoutEffect(()=>{
    if(held&&listFocused.current&&document.activeElement===document.body) recovery.current?.focus({preventScroll:true})
  },[held])
  function togglePin(key){
    updatePrefs({pins:pins.includes(key)?pins.filter(k=>k!==key):[...pins,key]})
  }
  const first=center.current.find(e=>e.kind==='diff')??center.current[0]
  const notice={diagnostic:'本机诊断提醒',diff:'模型名称有差异',low:'套餐余量 ≤ '+prefs.low+'%',slow:'检测到持续降速',
    stall:'长时间无输出',compact:'频繁压缩',disk:'磁盘空间持续减少',config:'配置保护异常',account:'Windows 账户风险'}[first?.kind]
  let message=filtered?empty.text:range==='active'?'暂无进行中的会话':'所选时间内暂无会话'
  if(loading) message=failed?'暂时读不到本机会话。请确认 Codex 已创建会话，侦探姬会自动重试。':'正在读取会话…'
  return <>
    <Instrument {...{selected,paused,combined,setCombined,time,filtered,dense}} speeds={table.speeds} stale={failed||loading}
      speedHelp={speedHelp} showHelp={()=>showHelp(selected.key,listRef.current.querySelector('tr[data-selected=true]'))}
      captureText={tools.linux?'如何核对':'如何采集'} captureGuide={live&&!isRemote(selected)?()=>tools.open('capture'):null}/>
    <section className="records" onKeyDown={navigate} onFocusCapture={e=>{listFocused.current=!!e.target.closest('.sessions')}}>
      <div className="toolbar live-toolbar">
        <h2>实时会话<span>{rows.length}</span></h2>
        <div className="search-tools">
          <label title="Ctrl 或 ⌘ + F 搜索，空格分隔多个关键词，方向键定位，回车选择">
            <Search/><input type="search" ref={search} placeholder="会话、项目、模型" aria-label="搜索会话、项目或设备"
              aria-keyshortcuts="Control+f Meta+f" aria-description="支持设备、模型和渠道。空格分词，方向键定位，回车选择。"
              value={query} onChange={e=>changeFilter({query:e.target.value})}/>
          </label>
          <DeviceFilter rows={table.allRows} device={device} change={device=>changeFilter({device})}/>
          <button aria-label="只看收藏" aria-pressed={onlyPins} title="只看收藏"
            onClick={()=>changeFilter({onlyPins:!onlyPins})}><Star/></button>
          <button aria-label="紧凑监控" aria-pressed={dense} title={dense?'展开仪表和明细':'紧凑监控'}
            onClick={()=>updatePrefs({density:dense?'full':'dense'})}>{dense?<Gauge/>:<Rows3/>}<span>{dense?'展开':'紧凑'}</span></button>
        </div>
        <Segments label="会话范围" value={range} onChange={setRange} options={[
          ['active',hasUnknown?'实时':'进行中','进行中的会话及近 1 小时未回报结束状态的远程会话'],
          ['1','近 1 小时'],['24','近 24 小时'],
        ]}/>
      </div>
      <div className="scope-line">
        {tools.desktop&&table.peaks&&<PeakButton peaks={table.peaks} open={openPeaks}/>}
        {!loading&&!failed&&<SpeedBreakdown rows={rows} speeds={table.speeds}/>}
        {held?<div className="held-task">
          <span role="status">{selected.unavailable?'原会话已离开监控范围':selected.finished?'仍在查看已结束的会话':'跟随的会话不在筛选结果中'}</span>
          {filtered&&!selected.unavailable?
            <button ref={recovery} onClick={reveal}>显示跟随会话</button>:
            range!=='24'&&<button ref={recovery} onClick={()=>setRange('24')}>查看近 24 小时</button>}
          {rows.length>0&&<button onClick={()=>select(rows[0].key)}>跟随下一条</button>}
        </div>:!goBack&&rows.length>0&&<span>{dense?'点击会话查看当前状态':'API 估值仅供比较，不代表订阅扣款'}</span>}
        {goBack&&<div className="held-task">来自提醒<button onClick={goBack}>返回原筛选</button></div>}
      </div>
      {failed && time && <div role="alert" className="notice">连接中断 · 下方数据截至 {clock(time)}，等待重连</div>}
      {!failed&&table.remoteUnavailable&&<div className="notice" role="status">暂时无法读取远程会话，当前仅显示本机数据。</div>}
      <div className="scroll" key={range} ref={listRef}>
        {loading||!rows.length ? <div className="empty"><span>{message}</span>
          {!loading&&filtered&&empty.expand&&<button onClick={()=>setRange('24')}>{onlyPins?'查看近 24 小时的收藏':'搜索近 24 小时'}</button>}
          {!loading&&filtered&&<button onClick={()=>changeFilter(allSessions)}>清除筛选</button>}
          {!loading&&!filtered&&!held&&range==='active'&&<>
            <span>在 Codex 发起任务即可自动测速。{tools.linux?'核对模型名时可导入回包。':'仅核对模型名时需要开启采集。'}</span>
            <button onClick={()=>setRange('1')}>查看近 1 小时</button>
          </>}
        </div> : <SessionTable {...{table,pins,togglePin,dense,showHelp}} select={inspect}/>}
      </div>
      {detailKey&&<Dialog title="会话状态" close={()=>setDetailKey(null)} variant="evidence-panel">
        <SessionStatus detail={detail} time={time} failed={failed||loading} ssh={table.ssh}/>
      </Dialog>}
      {!detailKey&&banner}
      <footer>
        {live ? <>{failed?<span className="warning">数据已暂停</span>:<span>每秒刷新</span>}
          {time&&<span>上次更新 {clock(time)}</span>}
          {!failed&&sshLabel(table.ssh)&&<span className="remote-status" title={sshHint(table.ssh)}>{sshLabel(table.ssh)}</span>}
          {skipped>0&&<span className="warning" title="部分日志缺失或记录损坏，已保留能读取的批次。">{skipped} 项读取不完整</span>}
          {!failed&&notice&&<button className="alert-link" onClick={()=>jump(first)}><ScanSearch/>{notice}</button>}
          <button className="source" onClick={()=>tools.open('capture')} title={tools.linux?'查看模型核对说明':'查看回包采集说明'}>
            {tools.linux?'回包核对说明':failed?'回包采集状态待确认':!time?'正在连接':table.capturing?'回包采集中':
              tools.phase==='idle'?'回包采集未开启':tools.phase==='waiting'?'等待退出 Codex':
              tools.phase==='checking'?'正在检查启动入口':
              ['error','timeout','unavailable'].includes(tools.phase)?'回包采集待重试':'回包采集连接中'}
          </button></>
          : <span>示例数据 · 仅供预览</span>}
      </footer>
    </section>
  </>
}

function useSmallWindow(){
  const query='(min-width:621px) and (max-height:700px)'
  const [small,setSmall]=useState(()=>matchMedia(query).matches)
  useEffect(()=>{
    const media=matchMedia(query)
    const resize=()=>setSmall(media.matches)
    media.addEventListener('change',resize)
    return ()=>media.removeEventListener('change',resize)
  },[])
  return small
}

// On Linux, only the dashboard collects sessions or writes preferences.
// Host authentication and the sending WebView decide the direction of each packet.
const dual=desktop?.platform==='linux'&&!!window.detectiveHost
const packets=new Map()
let packetId=0
if(dual)window.dualRead=id=>{
  const value=packets.get(id)
  packets.delete(id)
  return value
}
function relay(value){
  const id=++packetId
  packets.set(id,value)
  desktop.postMessage({action:'dual.signal',id})
}

function Companion(){
  const [state,receive]=useState(null)
  useLayoutEffect(()=>{
    function message({data}){
      if(!data?.dualPacket?.table)return
      const next=data.dualPacket
      receive(old=>{
        // Maintain the original notification edge when serializing an unchanged list.
        if(old&&JSON.stringify(old.center.arrival)===JSON.stringify(next.center.arrival)){
          return {...next,center:{...next.center,arrival:old.center.arrival}}
        }
        return next
      })
    }
    desktop.addEventListener('message',message)
    relay({type:'ready'})
    return ()=>{
      desktop.removeEventListener('message',message)
    }
  },[])
  const center={prefs:{appearance:initialAppearance},...state?.center,desktop:true,updatePrefs:patch=>relay({type:'prefs',patch})}
  useAppearance(center)
  if(!state)return null
  const restore=item=>relay({type:'restore',item:typeof item==='object'?item?.id:item})
  const followFromMini=task=>relay({type:'follow',key:task.key})
  // A refresh can change the default selection while the native list has keyboard focus.
  return <MiniView selectionFromTable {...state} {...{center,restore,followFromMini}} bridge={desktop}
    setCombined={(all,task)=>relay({type:'follow',key:all?null:task?.key})}
    closeWindow={()=>restore(null)}/>
}

function useCompanion({table,combined,setCombined,center,restore,followFromMini},paused,updateVersion){
  const last=useRef('')
  useLayoutEffect(()=>{
    if(!dual)return
    const {prefs,pending,weekReset,error,count,muted,arrival}=center
    const {rows,allRows,time,selected,meter,filtered,failed,remoteUnavailable,speeds,peaks}=table
    const packet={table:{rows,allRows,time,selected,meter,filtered,failed,remoteUnavailable,speeds,peaks},
      combined,paused,updateVersion,center:{prefs,pending,weekReset,error,count,muted,arrival}}
    const text=JSON.stringify(packet)
    if(text!==last.current){
      last.current=text
      relay(packet)
    }
    function message({data}){
      const v=data?.dualPacket
      if(!v)return
      if(v.type==='ready')relay(packet)
      if(v.type==='follow'){
        const row=rows.find(row=>row.key===v.key)
        if(row)followFromMini(row)
        else if(v.key===null)setCombined(true)
      }
      if(v.type==='restore'){
        if(v.item==null||['peaks','inbox','update'].includes(v.item))restore(v.item)
        else {
          const item=pending.find(item=>item.id===v.item)
          if(item)restore(item)
        }
      }
      if(v.type==='prefs'){
        const {miniPinned,miniSize}=v.patch??{}
        if(typeof miniPinned==='boolean')center.updatePrefs({miniPinned})
        else if(['standard','small','tech','cloud','dial'].includes(miniSize))center.updatePrefs({miniSize})
      }
    }
    desktop.addEventListener('message',message)
    return ()=>desktop.removeEventListener('message',message)
  })
}

export function App(props){
  return dual&&document.getElementById('root').dataset.compact==='true'?<Companion/>:<Dashboard {...props}/>
}

function Dashboard({previewPrefs,openMini=false}) {
  const [range,setRange] = useState('active')
  const [tab,setTab] = useState(0)
  const reduced=useReducedMotion()
  const [paused,setPaused] = useState(reduced)
  useEffect(()=>setPaused(reduced),[reduced])
  const [combined,showTotal] = useState(true)
  const [preview,setPreview] = useState(()=>!live&&(openMini||location.hash==='#mini'))
  const [watch,setWatch] = useState(null)
  const [data,selectRow] = useSessions(range)
  const [filters,setFilters]=useState(allSessions)
  const center=useAlerts(data,desktop,live?undefined:previewPrefs)
  const [appearance,setAppearance]=useAppearance(center)
  const {prefs}=center
  useEffect(()=>{
    if(!center.windows)return
    function receive({data}){
      if(data?.showIssues){
        center.setIssue('account')
        center.setOpen(false)
        setTab(5)
      }
    }
    desktop.addEventListener('message',receive)
    return ()=>desktop.removeEventListener('message',receive)
  },[center.windows,center.setOpen])
  const small=useSmallWindow()
  const dense=prefs.density==='dense'||(prefs.density==='auto'&&small)
  const rows=findSessions(data.rows,filters.query,prefs.pins,filters.onlyPins,filters.device)
  const selected=displayedTask(rows,data.allRows,data.selected,combined?null:watch)
  const table={...data,rows,filtered:!!filters.query.trim()||filters.onlyPins||!!filters.device,selected,
    meter:live?data.meter:{plan:'pro',minutes:10080,used:36,at:data.time},
    speeds:speedSummary(rows)}
  function setCombined(value,task=selected){
    showTotal(value)
    setWatch(value?null:taskIdentity(task))
  }
  function select(key){
    selectRow(key)
    if(!combined) setWatch(taskIdentity(data.allRows?.find(s=>s.key===key)))
  }
  useEffect(()=>{
    if(!combined&&!watch&&selected&&data.range===range) setWatch(taskIdentity(selected))
  },[combined,watch,selected,data.range,range])
  const [target,setTarget] = useState(null)
  const [localPrompt,setLocalPrompt] = useState(null)
  const [showPeaks,setShowPeaks] = useState(false)
  const tools=useTools(desktop,{...data,rows:data.allRows??data.rows,selected},tab===0?null:target)
  const [historyState,setHistoryState] = useState('sync')
  const [billingDay,setBillingDay] = useState(null)
  const [initialStats,setInitialStats] = useState('sessions')
  const [visit,setVisit] = useState(0)
  const listRef=useRef(null)
  const scrollRequest=useRef(null)
  const livePosition=useRef(null)
  const [origin,setOrigin]=useState(null)
  function reveal(){
    scrollRequest.current={key:selected.key}
    if(range==='active'&&selected.finished) setRange('24')
    setFilters(allSessions)
  }
  function rememberPosition(event){
    const list=listRef.current
    if(!list) return
    livePosition.current={range,list:list.scrollTop,workspace:event.currentTarget.scrollTop}
  }
  useLayoutEffect(()=>{
    const list=listRef.current
    const position=livePosition.current
    if(!list||position?.range!==range||scrollRequest.current) return
    list.scrollTop=position.list
    list.closest('.workspace').scrollTop=position.workspace
  },[tab,tools.compact,range])
  // A jump owns the scroll position once, after its range has loaded. Polling must never take it back.
  useLayoutEffect(()=>{
    const list=listRef.current, request=scrollRequest.current
    if(!request||!list||data.range!==range||data.failed) return
    scrollRequest.current=null
    if(request.restore){
      list.scrollTop=request.top
      list.closest('.records').querySelector('input[type="search"]').focus({preventScroll:true})
      return
    }
    const row=list.querySelector('tr[data-selected=true]')
    if(selected?.key!==request.key) return
    if(!row) return
    const bounds=row.getBoundingClientRect()
    const head=list.querySelector('thead')?.getBoundingClientRect().height??0
    list.scrollTop+=bounds.top-list.getBoundingClientRect().top-(list.clientHeight+head-bounds.height)/2
    row.querySelector('.session-name').focus({preventScroll:true})
  })
  function goBack(){
    scrollRequest.current={restore:true,top:origin.top}
    setRange(origin.range)
    setFilters(origin.filters)
    showTotal(origin.combined)
    setWatch(origin.watch)
    selectRow(origin.key)
    setOrigin(null)
  }
  const [period,setPeriod] = useState(()=>{
    const today=live?dayLabel(new Date()):'2026-12-21'
    return {hours:'24',from:today,to:today}
  })

  // Only an explicit user action can change the session being inspected.
  function choose(session) {
    setTarget(taskIdentity(session))
  }
  function navigate(next,stats='sessions',focus=null) {
    if(next===5)center.setIssue(null)
    if(next===tab && !focus) return
    if(next===5||(tab===5&&next===0)){
      setTab(next)
      return
    }
    setInitialStats(stats)
    if(tab===0 || tab===5 || focus){
      const entry=historyEntry(next,table.selected,focus)
      if(entry.confirmLocal){
        setLocalPrompt({name:sessionLabel(table.selected),next})
        return
      }
      choose(entry.session)
    }else if(next===3&&tab===1&&isRemote(target)){
      setLocalPrompt({name:sessionLabel(target),next})
      return
    }else if(next===3 && tab!==1) choose(null)
    if(focus) setPeriod(p=>({...p,hours:'24'}))
    if(next===0 && target) {
      if(!rows.some(s=>s.key===target.key)) setFilters(allSessions)
      select(target.key)
    }
    setTab(next)
  }
  function open(session) {
    choose(session)
    setTab(1)
  }
  function jump(item) {
    const {kind,session}=item
    center.markRead(item)
    center.setOpen(false)
    if(['account','disk','config','diagnostic'].includes(kind)){
      center.setIssue(item.topic??kind)
      setTab(5)
      return
    }
    setVisit(v=>v+1)
    if(['done','stall','compact'].includes(kind)){
      const matched=data.allRows?.find(s=>s.key===session.key)
      if(kind==='done'&&!isRemote(session)&&!matched){
        setPeriod(p=>({...p,hours:'24'}))
        open(session)
        return
      }
      if(tab===0&&!origin){
        setOrigin({range,filters,key:selected?.key,combined,watch,top:listRef.current?.scrollTop??0})
      }
      scrollRequest.current={key:session.key}
      if(!findSessions([matched??session],filters.query,prefs.pins,filters.onlyPins,filters.device).length)
        setFilters(allSessions)
      if(!data.rows.some(s=>s.key===session.key)) setRange('24')
      if(matched) select(session.key)
      else setCombined(false,session)
      choose(null)
      setTab(0)
    }else if(kind==='diff') navigate(3,'diff',session)
    else if(kind==='slow'){
      setPeriod(p=>({...p,hours:'24'}))
      setInitialStats('performance')
      choose(null)
      setTab(2)
    }else setTab(4)
  }
  const miniTarget=useRef(null)
  function followFromMini(task){
    selectRow(task.key)
    setCombined(false,task)
    scrollRequest.current={key:task.key}
  }
  function restore(item){
    if(item) scrollRequest.current=null
    miniTarget.current=item
    if(preview) setPreview(false)
    else tools.send('compact',{enabled:false})
  }
  // Wait for the desktop to restore its real size before opening a dialog or focusing a row.
  useLayoutEffect(()=>{
    if(tools.compact||!miniTarget.current) return
    const item=miniTarget.current
    miniTarget.current=null
    if(item==='inbox') center.setOpen(true)
    else if(item==='update') tools.setUpdateOpen(true)
    else if(item==='peaks') setShowPeaks(true)
    else jump(item)
  })
  const command=name=>desktop.postMessage({id:3,action:'window.'+name})
  const controls=framed&&<WindowControls maximized={tools.maximized} command={command}/>
  const resize=framed&&!tools.maximized&&<WindowResize
    start={edge=>desktop.postMessage({id:3,action:'window.resize',edge})}/>
  const still=paused||tools.hidden
  const mini={table,combined,setCombined,paused:still,center,restore,followFromMini}
  useCompanion(mini,paused,tools.updateVersion)
  if(tools.compact) return <MiniView {...mini} busy={!!tools.busy} error={tools.feedback?.error} updateVersion={tools.updateVersion}
    bridge={desktop} resize={resize} frame={framed?desktop:null} closeWindow={framed?()=>command('close'):()=>restore(null)}/>
  const banner=!tools.view&&!tools.updateOpen&&!center.open&&!localPrompt&&!showPeaks&&<AlertBanner center={center} jump={jump} askActivity={tab===0}/>
  return <>
  <main data-still={still||reduced||preview?'true':undefined} className={tab===0&&dense?'dense':''}>
    <Header {...{table,tab,paused,setPaused,historyState,tools,center,controls}} setTab={navigate} previewMini={()=>setPreview(true)}/>
    <div className="workspace" key={tab} onScrollCapture={rememberPosition}>
    {tab===0 ? <LiveView paused={still||preview} {...{table,range,setRange,select,combined,setCombined,tools,filters,setFilters,center,dense,jump,
      listRef,reveal,banner}} openPeaks={()=>setShowPeaks(true)} goBack={origin?goBack:null}/> :
      tab===5 ? <CommonIssues center={center} jump={jump}/> :
      tab===4 ? <Subscription {...{live,tools,billingDay,setBillingDay,prefs}} onState={setHistoryState}
        resets={table.failed?{state:'offline',events:[]}:table.resets}
        back={()=>navigate(0)}/> :
      <HistoryView key={tab+'-'+visit} title={tabs[tab]} {...{tab,live,target,choose,open,initialStats}}
        range={period} setRange={setPeriod} onState={setHistoryState} back={()=>navigate(0)}/>}
    {tab!==0&&banner}
    </div>
    {tools.view && <Toolbox tools={tools}/>}
    {showPeaks&&table.peaks&&<Leaderboard peaks={table.peaks} bridge={desktop} rows={table.allRows}
      following={combined?null:selected} close={()=>setShowPeaks(false)}/>}
    {center.open&&<AlertPanel {...{center,jump,appearance,setAppearance}} failed={table.failed}/>}
    {localPrompt&&<Dialog title="此页仅支持本机会话" close={()=>setLocalPrompt(null)}>
      <p className="local-explain">「{localPrompt.name}」是远程会话。{tabs[localPrompt.next]}只包含本机会话。</p>
      <div className="tool-actions">
        <button className="secondary" onClick={()=>setLocalPrompt(null)}>{tab===0?'留在实时监控':'留在请求明细'}</button>
        <button className="primary" onClick={()=>{choose(null);setTab(localPrompt.next);setLocalPrompt(null)}}>查看本机{tabs[localPrompt.next]}</button>
      </div>
    </Dialog>}
    {tools.updateOpen&&<Dialog title="软件更新" close={()=>tools.setUpdateOpen(false)}>
      <SoftwareUpdate tools={tools}/>
    </Dialog>}
    {center.closing&&<ClosePrompt closing={center.closing} chooseClose={center.chooseClose}/>}
  </main>
  {resize}
  {preview&&data.time&&<MiniPreview {...mini} closeWindow={()=>restore(null)}/>}
  </>
}
