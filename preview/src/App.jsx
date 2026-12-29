import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { ArrowRight, ChevronRight, Maximize2, Minimize2, Pause, PictureInPicture2, Play, ScanSearch, Search, Star, Rows3, Gauge, Settings } from 'lucide-react'
import { Segments, initialAppearance } from './Controls.jsx'
import { Audit, Instrument, TaskName } from './Instrument.jsx'
import { MiniPreview, MiniView } from './MiniView.jsx'
import { ClosePrompt, WindowControls, WindowResize } from './WindowControls.jsx'
import { Navigation, useReducedMotion } from './MotionUI.jsx'
import { clock, count, demoData, displayedTask, emptyResults, findSessions, formatSpeed, isRemote,
  labelState, pickRows, refreshTable, remoteHint, sessionLabel, speedSummary, sshHint, sshLabel, taskDetail, taskIdentity } from './sessions.mjs'

import { readLocal } from './local.mjs'
import { desktopBridge } from './desktop.mjs'
import { AlertBanner, AlertButton, AlertPanel, useAlerts } from './Alerts.jsx'
import { HistoryView } from './History.jsx'
import { Fee } from './Fee.jsx'
import { dayLabel, historyEntry } from './history.mjs'
import { Dialog } from './Dialog.jsx'
import { Subscription } from './Subscription.jsx'
import { QuotaLink } from './Quota.jsx'
import { useTools } from './useTools.js'
import { Toolbox, ToolButtons } from './Toolbox.jsx'

const live = document.getElementById('root').dataset.live === '1'
const desktop = desktopBridge(window,document.getElementById('root').dataset)
const framed = desktop && document.getElementById('root').dataset.frame === '1'
const tabs = ['实时监控','请求明细','统计分析','异常记录','订阅额度']

function useSessions(range) {
  const [table, setTable] = useState({rows:[],selected:null})
  useEffect(() => {
    const controller = new AbortController()
    const {signal} = controller
    let timer
    async function load() {
      try {
        let data
        if (live) {
          data = await readLocal('/sessions/' + (range === '24' ? '24' : '1'),signal)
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
  const disconnected = tab===0 ? table.failed : historyState==='error'
  const status = !live ? '离线示例' : disconnected ? '已断开 · 重连中' :
    tab!==0 ? (historyState==='sync'?'正在补读':'历史同步') :
    !table.time ? '正在连接' : '实时更新'
  const motion = paused ? '播放角色动画' : '暂停角色动画'
  const expand = full ? '退出全屏' : '全屏'
  const miniLabel = tools.desktop?'打开悬浮小窗':'预览悬浮小窗'
  return <>
    <header>
      <h1 title="Codex 侦探姬 0.2.24 · 非官方会话监控工具">
        <img width="42" height="42" alt="" src="./detective.png"/><span>Codex 侦探姬</span>
      </h1>
      <h2 className="page-heading">{tabs[tab]}</h2>
      <div className={'connection'+(!live?' sample':disconnected?' error':'')} role="status">{status}</div>
      <AlertButton center={center}/>
      {live && <ToolButtons tools={tools}/>}
      {tab===0 && (tools.desktop||!live) && !full && <button className="mini-button" aria-label={miniLabel}
        title={miniLabel} disabled={!!tools.busy} onClick={tools.desktop?()=>tools.send('compact',{enabled:true}):previewMini}>
        <PictureInPicture2/></button>}
      {tab===0 && <button aria-label={motion} title={motion} onClick={()=>setPaused(!paused)}>
        {paused?<Play/>:<Pause/>}
      </button>}
      {document.fullscreenEnabled && <button aria-label={expand} title={expand}
        onClick={()=>full ? document.exitFullscreen() : document.documentElement.requestFullscreen()}>
        {full?<Minimize2/>:<Maximize2/>}
      </button>}
      {controls}
    </header>
    <Navigation {...{tabs,tab,setTab}}>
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

function SessionTable({table,select,pins,togglePin,dense}) {
  const headers=['会话','近 60 秒','上批速度','输出 / API 估值','会话设置','请求模型','回包模型','核对结果','上批回报','状态']
  return <table className={'sessions'+(table.failed?' stale':'')}>
    <thead><tr>{headers.map((h,i)=><th key={h}>{h}{(i===1||i===2)&&<small> tok/s</small>}</th>)}</tr></thead>
    <tbody>{table.rows.map(s=>{
      const label = labelState(s,table.time,table.failed)
      const selected=table.selected?.key===s.key
      const remote=isRemote(s)
      const missing=remote&&s.minute_tokens==null
      const sourceHint=remoteHint(s)
      const pinned=pins.includes(s.key)
      const detail=taskDetail(s,table.time,table.failed)
      return <tr key={s.key} data-selected={selected} data-remote={remote||undefined} onClick={event=>{
        event.currentTarget.querySelector('.session-name').focus({preventScroll:true})
        select(s.key)
      }}>
        <td title={[sessionLabel(s),s.project,'会话设置 '+s.model,detail].filter(Boolean).join(' · ')}>
          <div className="session-title">
            <button className="favorite" aria-label={'收藏 '+s.name} aria-pressed={pinned}
              title={pinned?'取消收藏':'收藏并排在前面'} onClick={e=>{e.stopPropagation();togglePin(s.key)}}><Star/></button>
            <button className="session-name" aria-pressed={selected} aria-label={remote?s.device+' '+s.name:s.name}>
              <span className="row-name">{remote&&<span className="device-mark">{s.device}</span>}<TaskName name={s.name}/></span>
              {s.project&&<span className="project-name">{s.project}</span>}
            </button>
          </div>
        </td>
        <td className="speed" data-missing={missing||undefined} title={sourceHint}>{formatSpeed(s.rate)}{!missing&&<small> tok/s</small>}</td>
        <td><small>上批 </small>{formatSpeed(s.batch)}</td>
        <td className="with-cost" title="本轮输出及整轮 API 等值"><small>输出 </small>{count(s.total)}
          {!missing&&<Fee compact row={{usd:s.turn_usd,partial:s.turn_partial}}/>}</td>
        <td title={s.model}>{s.model}</td><Report s={s}/>
        <td title={detail}>{clock(s.at)}</td>
        <td title={sourceHint||detail} className={table.failed||s.activity==='approval'?'warning':label==='有更新'?'good':'muted'}>
          <span className={dense?'state-detail':'state-label'}>{dense?detail:label}</span>
          <ChevronRight aria-hidden="true" className="row-disclosure"/></td>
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
    <span>本机 <b>{formatSpeed(local.total)}</b></span>
    <span>远程 <b>{formatSpeed(measured.total)}</b></span>
    <span>合计 <b className="good">{formatSpeed(speeds.total)}</b> tok/s</span>
    {missing>0&&<span className="missing-speed">{missing} 个远程未计速</span>}
  </div>
}

function LiveView({table,paused,range,setRange,select,combined,setCombined,tools,filters,setFilters,center,dense,jump,
  listRef,goBack,banner}) {
  const [detailKey,setDetailKey]=useState(null)
  const {prefs,updatePrefs}=center
  const {rows,selected,time,failed,skipped}=table
  const detail=detailKey&&table.allRows?.find(s=>s.key===detailKey)
  function inspect(key){
    select(key)
    if(dense||matchMedia('(max-width: 740px)').matches) setDetailKey(key)
  }
  const loading=table.range!==range
  const hasUnknown=rows.some(s=>isRemote(s)&&s.finished==null)
  const {query,onlyPins}=filters
  const {pins}=prefs
  const filtered=onlyPins||!!query.trim()
  const empty=emptyResults(filters,pins,range)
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
  const notice={diff:'模型名称有差异',low:'套餐余量 ≤ '+prefs.low+'%',slow:'检测到持续降速',stall:'长时间无输出'}[first?.kind]
  let message=filtered?empty.text:range==='active'?'暂无进行中的会话':'所选时间内暂无会话'
  if(loading) message=failed?'暂时读不到本机会话。请确认 Codex 已创建会话，侦探姬会自动重试。':'正在读取会话…'
  return <>
    <Instrument {...{selected,paused,combined,setCombined,time,filtered,dense}} speeds={table.speeds} stale={failed||loading}
      captureGuide={live&&!isRemote(selected)?()=>tools.open('capture'):null}/>
    <section className="records" onFocusCapture={e=>{listFocused.current=!!e.target.closest('.sessions')}}>
      <div className="toolbar live-toolbar">
        <h2>实时会话<span>{rows.length}</span></h2>
        <div className="search-tools">
          <label><Search/><input type="search" placeholder="会话、项目、设备" aria-label="搜索会话、项目或设备"
            value={query} onChange={e=>setFilters({...filters,query:e.target.value})}/></label>
          <button aria-label="只看收藏" aria-pressed={onlyPins} title="只看收藏"
            onClick={()=>setFilters({...filters,onlyPins:!onlyPins})}><Star/></button>
          <button aria-label="紧凑监控" aria-pressed={dense} title={dense?'展开仪表和明细':'紧凑监控'}
            onClick={()=>updatePrefs({density:dense?'full':'dense'})}>{dense?<Gauge/>:<Rows3/>}<span>{dense?'展开':'紧凑'}</span></button>
        </div>
        <Segments label="会话范围" value={range} onChange={setRange} options={[
          ['active',hasUnknown?'实时':'进行中','进行中的会话及近 1 小时未回报结束状态的远程会话'],
          ['1','近 1 小时'],['24','近 24 小时'],
        ]}/>
      </div>
      <div className="scope-line">
        {!loading&&!failed&&<SpeedBreakdown rows={rows} speeds={table.speeds}/>}
        {held?<div className="held-task">
          <span role="status">{selected.unavailable?'原会话已离开监控范围':selected.finished?'仍在查看已结束的会话':'跟随的会话不在筛选结果中'}</span>
          {range!=='24'&&<button ref={recovery} onClick={()=>setRange('24')}>查看近 24 小时</button>}
          {rows.length>0&&<button onClick={()=>select(rows[0].key)}>跟随下一条</button>}
        </div>:!goBack&&rows.length>0&&<span>{dense?'点击会话查看当前状态':'API 估值仅供比较，不代表订阅扣款'}</span>}
        {goBack&&<div className="held-task">来自提醒<button onClick={goBack}>返回原筛选</button></div>}
      </div>
      {failed && time && <div role="alert" className="notice">连接中断 · 下方数据截至 {clock(time)}，等待重连</div>}
      {!failed&&table.remoteUnavailable&&<div className="notice" role="status">暂时无法读取远程会话，当前仅显示本机数据。</div>}
      <div className="scroll" key={range} ref={listRef}>
        {loading||!rows.length ? <div className="empty"><span>{message}</span>
          {!loading&&filtered&&empty.expand&&<button onClick={()=>setRange('24')}>{onlyPins?'查看近 24 小时的收藏':'搜索近 24 小时'}</button>}
          {!loading&&filtered&&<button onClick={()=>setFilters({query:'',onlyPins:false})}>清除筛选</button>}
          {!loading&&!filtered&&!held&&range==='active'&&<>
            <span>在 Codex 发起任务即可自动测速。仅核对模型名时需要开启采集。</span>
            <button onClick={()=>setRange('1')}>查看近 1 小时</button>
          </>}
        </div> : <SessionTable {...{table,pins,togglePin,dense}} select={inspect}/>}
      </div>
      {detailKey&&<Dialog title="会话状态" close={()=>setDetailKey(null)} variant="evidence-panel">
        {detail?<><h3>{sessionLabel(detail)}</h3><p>{taskDetail(detail,time,failed)} · {isRemote(detail)?detail.device:'本机会话'}</p>
          <dl>{[['近 60 秒',formatSpeed(detail.rate)+' tok/s'],['上批速度',formatSpeed(detail.batch)+' tok/s'],
            ['上批回报',clock(detail.at)],['会话设置',detail.model],['请求模型',detail.requested],['回包模型',detail.reported],
            ['核对结果',detail.status],['本轮输出',count(detail.total)+' tokens'],['API 估值',<Fee row={{usd:detail.turn_usd,partial:detail.turn_partial}}/>]].map(
              ([label,value])=><div key={label}><dt>{label}</dt><dd>{value||'—'}</dd></div>)}</dl>
          <p>{remoteHint(detail)||'API 估值仅供比较，不代表订阅扣款。'}</p></>:<p>该任务已离开监控范围。</p>}
      </Dialog>}
      {!detailKey&&banner}
      <footer>
        {live ? <>{failed?<span className="warning">数据已暂停</span>:<span>每秒刷新</span>}
          {time&&<span>上次更新 {clock(time)}</span>}
          {!failed&&sshLabel(table.ssh)&&<span className="remote-status" title={sshHint(table.ssh)}>{sshLabel(table.ssh)}</span>}
          {skipped>0&&<span className="warning">{skipped} 条读取失败</span>}
          {!failed&&notice&&<button className="alert-link" onClick={()=>jump(first)}><ScanSearch/>{notice}</button>}
          <button className="source" onClick={()=>tools.open('capture')} title="查看回包采集说明">
            {failed?'回包采集状态待确认':!time?'正在连接':table.capturing?'回包采集中':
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

export function App() {
  const [appearance,setAppearance]=useState(initialAppearance)
  const [range,setRange] = useState('active')
  const [tab,setTab] = useState(0)
  const reduced=useReducedMotion()
  const [paused,setPaused] = useState(reduced)
  useEffect(()=>setPaused(reduced),[reduced])
  const [combined,showTotal] = useState(true)
  const [preview,setPreview] = useState(()=>!live&&location.hash==='#mini')
  const [watch,setWatch] = useState(null)
  const [data,selectRow] = useSessions(range)
  const [filters,applyFilters]=useState({query:'',onlyPins:false})
  const center=useAlerts(data,desktop)
  const {prefs}=center
  const small=useSmallWindow()
  const dense=prefs.density==='dense'||(prefs.density==='auto'&&small)
  const rows=findSessions(data.rows,filters.query,prefs.pins,filters.onlyPins)
  const selected=displayedTask(rows,data.allRows,data.selected,combined?null:watch)
  const table={...data,rows,filtered:!!filters.query.trim()||filters.onlyPins,selected,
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
  function setFilters(value){
    setWatch(null)
    applyFilters(value)
  }
  useEffect(()=>{
    if(!combined&&!watch&&selected&&data.range===range) setWatch(taskIdentity(selected))
  },[combined,watch,selected,data.range,range])
  const [target,setTarget] = useState(null)
  const [localPrompt,setLocalPrompt] = useState(null)
  const tools=useTools(desktop,{...data,rows:data.allRows??data.rows,selected},tab===0?null:target)
  const [historyState,setHistoryState] = useState('sync')
  const [billingDay,setBillingDay] = useState(null)
  const [initialStats,setInitialStats] = useState('sessions')
  const [visit,setVisit] = useState(0)
  const listRef=useRef(null)
  const scrollRequest=useRef(null)
  const livePosition=useRef(null)
  const [origin,setOrigin]=useState(null)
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
    applyFilters(origin.filters)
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
    if(next===tab && !focus) return
    setInitialStats(stats)
    if(tab===0 || focus){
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
      if(!rows.some(s=>s.key===target.key)) setFilters({query:'',onlyPins:false})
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
    setVisit(v=>v+1)
    if(['done','stall'].includes(kind)){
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
      if(!findSessions([matched??session],filters.query,prefs.pins,filters.onlyPins).length)
        setFilters({query:'',onlyPins:false})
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
    else jump(item)
  })
  const controls=framed&&<WindowControls maximized={tools.maximized} compact={tools.compact}
    command={name=>desktop.postMessage({id:3,action:'window.'+name})}/>
  const resize=framed&&!tools.maximized&&<WindowResize
    start={edge=>desktop.postMessage({id:3,action:'window.resize',edge})}/>
  const mini={table,combined,setCombined,paused,center,restore,followFromMini,controls}
  if(tools.compact) return <>
    <MiniView {...mini} busy={!!tools.busy} error={tools.feedback?.error}/>
    {resize}
  </>
  const banner=!tools.view&&!center.open&&!localPrompt&&<AlertBanner center={center} jump={jump}/>
  return <>
  <main data-still={paused||reduced||preview?'true':undefined} className={tab===0&&dense?'dense':''}>
    <Header {...{table,tab,paused,setPaused,historyState,tools,center,controls}} setTab={navigate} previewMini={()=>setPreview(true)}/>
    <div className="workspace" key={tab} onScrollCapture={rememberPosition}>
    {tab===0 ? <LiveView paused={paused||preview} {...{table,range,setRange,select,combined,setCombined,tools,filters,setFilters,center,dense,jump,
      listRef,banner}} goBack={origin?goBack:null}/> :
      tab===4 ? <Subscription {...{live,tools,billingDay,setBillingDay,prefs}} onState={setHistoryState}
        resets={table.failed?{state:'offline',events:[]}:table.resets}
        back={()=>navigate(0)}/> :
      <HistoryView key={tab+'-'+visit} title={tabs[tab]} {...{tab,live,target,choose,open,initialStats}}
        range={period} setRange={setPeriod} onState={setHistoryState} back={()=>navigate(0)}/>}
    {tab!==0&&banner}
    </div>
    {tools.view && <Toolbox tools={tools}/>}
    {center.open&&<AlertPanel {...{center,jump,appearance,setAppearance}} failed={table.failed}/>}
    {localPrompt&&<Dialog title="此页仅支持本机会话" close={()=>setLocalPrompt(null)}>
      <p className="local-explain">「{localPrompt.name}」是远程会话。{tabs[localPrompt.next]}只包含本机会话。</p>
      <div className="tool-actions">
        <button className="secondary" onClick={()=>setLocalPrompt(null)}>{tab===0?'留在实时监控':'留在请求明细'}</button>
        <button className="primary" onClick={()=>{choose(null);setTab(localPrompt.next);setLocalPrompt(null)}}>查看本机{tabs[localPrompt.next]}</button>
      </div>
    </Dialog>}
    {center.closing&&<ClosePrompt closing={center.closing} chooseClose={center.chooseClose}/>}
  </main>
  {resize}
  {preview&&data.time&&<MiniPreview {...mini}/>}
  </>
}
