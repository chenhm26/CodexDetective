import { useEffect, useRef, useState } from 'react'
import { Bell, BellOff, ChartNoAxesColumn, ChevronDown, ChevronRight, CircleCheck, Clock3, Gauge, PanelTop,
  Laptop, Monitor, RefreshCcw, ScanSearch, Search, ShieldAlert, Star, Wallet, X } from 'lucide-react'
import { deviceKinds, healthAlerts, accountStep, alertDigest, alertGroups, alertStep, bannerEnabled, categories, defaults, filterAlerts, notification, popupEvents } from './alerts.mjs'
import { clock, elapsed, sessionLabel } from './sessions.mjs'
import { TaskName } from './Instrument.jsx'
import { weekSunMs } from './WeekSun.jsx'
import { miniStyles } from './MiniStyles.jsx'
import { Dialog } from './Dialog.jsx'
import { Appearance, Segments, SwitchRow } from './Controls.jsx'
import './alerts.css'

const storageKey='detective.settings.v1'
function loadPrefs(bridge) {
  try {
    const raw=bridge?document.getElementById('root').dataset.settings:localStorage.getItem(storageKey)
    const value=JSON.parse(raw||'{}')
    if(!Array.isArray(value.pins)||!Array.isArray(value.disabled)) return defaults
    if(!miniStyles.some(([id])=>id===value.miniSize)) delete value.miniSize
    if(typeof value.miniPinned!=='boolean') delete value.miniPinned
    if(![0,10,20,30,40,50,60].includes(value.miniTransparency)) delete value.miniTransparency
    return {...defaults,...value,pinnedOnly:value.pinnedOnly===true,system:!!bridge&&value.system===true}
  } catch {
    return defaults
  }
}

function setEnabled(disabled,id,enabled){
  const rest=disabled.filter(k=>k!==id)
  return enabled?rest:[...rest,id]
}

export function useAlerts(data,bridge,previewPrefs) {
  const [prefs,setPrefs]=useState(()=>({...loadPrefs(bridge),...previewPrefs}))
  const [open,setOpen]=useState(false)
  const [closing,setClosing]=useState(null)
  const [error,setError]=useState('')
  const [recent,setRecent]=useState([])
  const [sessionAlerts,setSessionAlerts]=useState([])
  const [account,setAccount]=useState(null)
  const windows=!!bridge?.addEventListener&&!bridge.platform
  const watching=windows&&!prefs.disabled.includes('account')
  const [issue,setIssue]=useState(null)
  const [health,setHealth]=useState({})
  const risks=healthAlerts(health,prefs)
  const previousRisks=useRef([])
  const [arrival,setArrival]=useState([])
  const [weekReset,setWeekReset]=useState(null)
  const last=useRef(null)
  const now=Math.floor(Date.now()/1000)
  const muted=prefs.muteUntil>now
  useEffect(()=>{
    if(!bridge?.addEventListener) return
    function receive({data}){
      if(data?.showAlerts) setOpen(true)
      if(data?.healthStatus) setHealth(data.healthStatus)
      if(typeof data?.closePrompt==='boolean') setClosing(data.closePrompt?{}:null)
      if(data?.closeError) setClosing(old=>old&&{error:data.closeError})
      if(data?.closeAction) setPrefs(old=>(old.closeAction??'ask')===data.closeAction?
        old:{...old,closeAction:data.closeAction})
      if(data?.miniSettings){
        const {miniSize,miniTransparency,miniPinned=true}=data.miniSettings
        setPrefs(old=>({...old,miniSize,miniTransparency,miniPinned}))
        setError('')
      }
      if(data?.systemDenied) setPrefs(old=>({...old,system:false}))
      if(typeof data?.watchAccount==='boolean')
        setPrefs(old=>({...old,disabled:setEnabled(old.disabled,'account',data.watchAccount)}))
      if(data?.activityRestore!==undefined)
        setPrefs(old=>({...old,shareActivity:data.activityRestore??undefined}))
      if(['auto','light','dark'].includes(data?.appearanceRestore))
        setPrefs(old=>({...old,appearance:data.appearanceRestore}))
      if(data?.monitorError) setError(data.monitorError)
    }
    bridge.addEventListener('message',receive)
    return ()=>bridge.removeEventListener('message',receive)
  },[bridge])
  function announce(events){
    const at=Math.floor(Date.now()/1000)
    if(bannerEnabled(prefs,at)&&!document.hidden){
      // The sunrise replaces only its matching banner, never the inbox item.
      const ids=popupEvents(events,prefs).filter(e=>!e.weekReset).map(e=>e.id)
      if(ids.length)setArrival(ids)
    }
    const kind=notification(events,prefs,at)
    if(bridge&&kind){
      try {bridge.postMessage({id:2,action:'notice',kind})}
      catch {setError('系统通知未发出')}
    }
  }
  useEffect(()=>{
    const events=risks.filter(e=>!previousRisks.current.includes(e.id))
    previousRisks.current=risks.map(e=>e.id)
    if(events.length)announce(events)
  },[health,prefs.disabled])
  useEffect(()=>{
    if(!watching){setAccount(null);return}
    let timer
    function stale(){
      setAccount(old=>accountStep(old,{state:'unknown'}))
    }
    function receive({data}){
      if(!data?.accountStatus)return
      clearTimeout(timer)
      setAccount(old=>accountStep(old,data.accountStatus))
      timer=setTimeout(stale,10000)
    }
    timer=setTimeout(stale,10000)
    bridge.addEventListener('message',receive)
    return ()=>{
      clearTimeout(timer)
      bridge.removeEventListener('message',receive)
    }
  },[bridge,watching])
  useEffect(()=>{
    if(account?.notify)announce([account.item])
  },[account])
  useEffect(()=>{
    // Derive events from the full feed. Changing a filter, threshold or mute never replays old events.
    const before=last.current
    const result=alertStep(before?.result,data,prefs)
    last.current={result,prefs}
    setSessionAlerts(result.current)
    if(!bannerEnabled(prefs,Math.floor(Date.now()/1000))||prefs.disabled.includes('restored')||data.failed){
      setWeekReset(null)
    }else if(result.weekReset&&!document.hidden){
      setWeekReset({at:result.weekReset,started:performance.now()})
    }
    if(result.recent.length) setRecent(old=>[...result.recent,...old].slice(0,20))
    // A completion can arrive while editing preferences. Keep it without replaying a threshold.
    const events=before?.prefs===prefs?result.events:result.recent
    if(events.length)announce(events)
  },[data,prefs,bridge])
  useEffect(()=>{
    if(!weekReset)return
    const clear=()=>setWeekReset(null)
    const timer=setTimeout(clear,weekSunMs)
    document.addEventListener('visibilitychange',clear)
    return ()=>{
      clearTimeout(timer)
      document.removeEventListener('visibilitychange',clear)
    }
  },[weekReset])
  function chooseClose(choice,remember=false){
    if(!closing||closing.pending) return
    // Let the host save and acknowledge before dismissing or actually exiting.
    const value=remember&&choice!=='cancel'?{...prefs,closeAction:choice}:null
    setClosing({pending:true})
    try {
      bridge.postMessage({id:4,action:'window.choose',choice,value})
    } catch {
      setClosing({error:'无法连接桌面窗口，请重试。'})
    }
  }
  function updatePrefs(patch) {
    if(patch.pins?.length>64){
      setError('最多收藏 64 个会话，请先取消一些收藏。')
      setOpen(true)
      return
    }
    const value={...prefs,...patch}
    setError('')
    setPrefs(value)
    try {
      if(bridge) bridge.postMessage({id:1,action:'preferences',value})
      else if(!previewPrefs) localStorage.setItem(storageKey,JSON.stringify(value))
    } catch {
      if(patch.appearance){
        setPrefs(prefs)
        setError('无法连接桌面窗口，外观未更改。')
      }else if(patch.disabled){
        setPrefs(prefs)
        setError('无法连接桌面窗口，提醒设置未更改。')
      }else if(patch.shareActivity!==undefined){
        setPrefs(prefs)
        setError('无法连接桌面窗口，设备统计选择未更改。')
      }else if(patch.closeAction){
        setPrefs(prefs)
        setError('关闭选项未保存，请重试。')
      }else if(bridge&&(patch.miniSize||patch.miniTransparency!==undefined||patch.miniPinned!==undefined)){
        setPrefs(prefs)
        setError('无法连接桌面窗口，悬浮窗设置未更改。')
      }else setError('本次修改仅在当前窗口内有效')
    }
  }
  const visible=recent.filter(e=>!prefs.disabled.includes(e.kind))
  function readItems(items){
    const ids=new Set(items.map(e=>e.id))
    setRecent(old=>old.map(e=>ids.has(e.id)?{...e,read:true}:e))
  }
  function markRead(item){
    if(!item.read&&['done','restored'].includes(item.kind)) readItems([item])
  }
  const current=[...(watching&&account?.item?[account.item]:[]),...risks,...sessionAlerts]
  const pending=[...visible.filter(e=>!e.read),...current]
  return {prefs,updatePrefs,closing,chooseClose,open,setOpen,muted,now,error,desktop:!!bridge,bridge,
    windows,watching,issue,setIssue,health,setHealth,risks,account:watching?account:null,enable:(id,on)=>updatePrefs({disabled:setEnabled(prefs.disabled,id,on)}),
    deviceSync:data.resets?.deviceSync,platform:bridge?.platform,arrival,pending,weekReset,
    current,recent:visible,markRead,readItems,clear:()=>setRecent([]),count:pending.length}
}

export function AlertButton({center}) {
  const {count,error,muted,setOpen}=center
  const label=(count?count+' 条提醒':'提醒与偏好')+(muted?' · 已静音':'')
  return <button className="alert-button" title={error||label} aria-label={label}
    onClick={()=>setOpen(true)}>{muted?<BellOff/>:<Bell/>}
    {(error||count>0)&&<b>{error?'!':count>99?'99+':count}</b>}<span>{count?'条提醒':'提醒'}</span></button>
}

const symbols={diagnostic:ShieldAlert,disk:Gauge,config:ShieldAlert,compact:RefreshCcw,done:CircleCheck,stall:Clock3,low:Wallet,slow:Gauge,diff:ScanSearch,restored:RefreshCcw,many:Bell,account:ShieldAlert}
const destinations={diagnostic:'查看原因',disk:'查看占用',config:'检查配置',compact:'查看任务',done:'查看任务',stall:'查看任务',low:'查看额度',restored:'查看额度',diff:'核对模型',slow:'查看趋势',account:'查看处理步骤'}
export function KindIcon({kind}){
  const Icon=symbols[kind]
  return <span className="kind-icon" data-kind={kind}><Icon aria-hidden="true"/></span>
}

function AlertRow({item,jump,compact,grouped,pins}){
  const {kind,detail,read,session,time}=item
  const recent=kind==='done'||kind==='restored'
  const label=grouped&&kind==='stall'?elapsed(item.wait)+'无输出':categories[kind]
  const text=grouped&&session?sessionLabel(session):detail
  const project=session?.project
  const pinned=session&&pins.includes(session.key)
  const full=[label,pinned&&'已收藏',project,text,read&&'已读'].filter(Boolean).join(' · ')
  return <button className={'alert-item '+kind} title={full} data-read={read||undefined}
    aria-label={full} onClick={()=>jump(item)}>
    {!grouped&&<KindIcon kind={kind}/>}
    <span className="alert-copy">
      <span className="alert-label"><strong>{label}</strong>
        {pinned&&<Star/>}{project&&<span>{project}</span>}
      </span>
      {compact?<TaskName name={text}/>:<span>{text}</span>}</span>
    {read&&<small>已读</small>}
    {recent&&!compact&&<time>{clock(time)}</time>}<ChevronRight aria-hidden="true"/>
  </button>
}

export function AlertList({items,jump,pins=[],compact=false,group=false,filtered=false}){
  if(!group) return items.map(item=><AlertRow key={item.id} {...{item,jump,compact,pins}}/>)
  return alertGroups(items).map(({kind,items:rows})=>{
    if(rows.length<4) return <AlertList key={kind} items={rows} {...{jump,compact,pins}}/>
    const info=alertDigest(rows)
    return <details key={kind} className="alert-group" open={filtered||undefined}>
      <summary><KindIcon kind={kind}/><span className="alert-copy"><strong>{info.title}</strong>
        <span>{info.detail}</span></span><ChevronDown aria-hidden="true"/></summary>
      {rows.map(item=><AlertRow key={item.id} grouped {...{item,jump,compact,pins}}/>)}
    </details>
  })
}

export function useAlertBanner({arrival,pending,prefs,muted},returnFocus){
  const [ids,setIds]=useState([])
  const banner=useRef(null)
  const focused=useRef(false)
  // A banner belongs to the current view. Never replay it after closing a dialog or the mini window.
  const last=useRef(arrival)
  useEffect(()=>{
    if(last.current===arrival) return
    last.current=arrival
    setIds(old=>[...new Set([...arrival,...old])])
  },[arrival])
  useEffect(()=>{
    if(!ids.length) return
    const timer=setTimeout(()=>{
      if(!focused.current&&!banner.current?.matches(':hover')) setIds([])
    },7000)
    return ()=>clearTimeout(timer)
  },[ids])
  const items=muted||prefs.banner===false?[]:popupEvents(pending.filter(item=>ids.includes(item.id)),prefs)
  useEffect(()=>{
    // Discard hidden IDs so a later pin or unmute cannot replay an earlier banner.
    if(items.length===ids.length)return
    const visible=new Set(items.map(item=>item.id))
    setIds(old=>old.filter(id=>!ids.includes(id)||visible.has(id)))
  },[ids,items])
  function dismiss(){
    returnFocus?.current?.focus()
    focused.current=false
    setIds([])
  }
  const resume=()=>setIds(old=>old.length?[...old]:old)
  // Focus left on the ordinary mini bell must not pin a later notification.
  const bindings={ref:banner,onMouseLeave:resume,
    onFocus:()=>{focused.current=items.length>0},
    onBlur:()=>{focused.current=false;resume()},
    onKeyDown:e=>{if(e.key==='Escape') dismiss()}}
  return {items,dismiss,bindings}
}

const activityInfo='随预告发送随机编号、平台和应用版本，不含账号或对话。'

function ActivityChoice({center}){
  if(!center.desktop||document.getElementById('root').dataset.activity!=='1'||
    center.prefs.shareActivity!==undefined) return null
  return <section className="activity-choice" aria-label="设备统计">
    <div><strong>愿意帮助我们统计活跃设备吗？</strong>
      <span>{activityInfo}可在偏好设置中关闭。</span>
      {center.error&&<span role="alert">{center.error}</span>}
    </div>
    <div className="activity-actions">
      <button onClick={()=>center.updatePrefs({shareActivity:false})}>不参与</button>
      <button onClick={()=>center.updatePrefs({shareActivity:true})}>参与统计</button>
    </div>
  </section>
}

export function AlertBanner({center,jump,askActivity}){
  const {items,dismiss,bindings}=useAlertBanner(center)
  if(!items.length) return askActivity?<ActivityChoice center={center}/>:null
  const {kind,title,detail}=alertDigest(items)
  function visit(){
    dismiss()
    if(items.length===1) jump(items[0])
    else center.setOpen(true)
  }
  const action=items.length>1?'查看全部':destinations[kind]
  return <section {...bindings} className="alert-banner" aria-label="新提醒" data-kind={kind}>
    <button className="banner-open" aria-label={'查看提醒 '+title+' '+detail+' '+action} onClick={visit}>
      <KindIcon kind={kind}/>
      <span className="alert-copy" role="status"><strong>{title}</strong><TaskName name={detail}/></span>
      <span className="banner-action">{action}<ChevronRight aria-hidden="true"/></span>
    </button>
    <button aria-label="收起横幅" title="收起横幅，保留提醒" onClick={dismiss}>{kind==='account'?'稍后':<X/>}</button>
  </section>
}

function AlertLog({center,jump,failed,filters,setFilters}){
  const {query,onlyPins}=filters
  const input=useRef(null)
  const {pins}=center.prefs
  const filtered=onlyPins||!!query.trim()
  const recent=filterAlerts(center.recent,query,onlyPins,pins)
  const current=filterAlerts(center.current,query,onlyPins,pins)
  const unread=recent.filter(e=>!e.read)
  const total=center.recent.length+center.current.length
  const count=recent.length+current.length
  function update(changes){
    input.current.closest('dialog').scrollTop=0
    setFilters({...filters,...changes})
  }
  return <div className="alert-log">
    {(total>0||filtered)&&<div className="alert-filters">
      <div className="search-tools">
        <label><Search/><input ref={input} type="search" placeholder="任务、项目、设备、类型" aria-label="搜索提醒"
          value={query} onChange={e=>update({query:e.target.value})}/></label>
        <button aria-label="只看收藏提醒" title="只看收藏任务的提醒" aria-pressed={onlyPins}
          onClick={()=>update({onlyPins:!onlyPins})}><Star/>收藏</button>
      </div>
      {filtered&&<div className="alert-matches"><span role="status">匹配 {count} / {total} 条</span>
        <button onClick={()=>{update({query:'',onlyPins:false});input.current.focus()}}>重置筛选</button></div>}
    </div>}
    {failed&&<p>已断开，等待重连后继续判断。</p>}
    {recent.length>0&&<>
      <h3>本次运行 <small>{unread.length?unread.length+' 条未读':filtered?'已读':'全部已读'}</small>
        {unread.length>0&&<button onClick={()=>center.readItems(unread)}>{filtered?'标为已读':'全部已读'}</button>}
        {!filtered&&<button onClick={center.clear}>清除记录</button>}</h3>
      <AlertList items={recent} {...{jump,pins,filtered}} group/>
    </>}
    {current.length>0&&<>
      <h3>当前提醒 <small>{current.length} 条{!filtered&&!current.some(e=>deviceKinds.includes(e.kind))&&' · 所有监控会话'}</small></h3>
      <AlertList items={current} {...{jump,pins,filtered}} group/>
    </>}
    {!count&&(filtered?<div className="alert-empty">
      <p>没有匹配的提醒</p>
      <span>{onlyPins&&!pins.length?'在实时会话里点星标收藏任务。':'试试其他关键词，或重置筛选查看全部。'}</span>
    </div>:!failed&&<p>暂无提醒记录。</p>)}
  </div>
}

function SyncSettings({bridge,deviceSync}) {
  const [setup,setSetup]=useState(false)
  const [entered,setEntered]=useState('')
  const [visible,setVisible]=useState('')
  const [reply,setReply]=useState(null)
  const [error,setError]=useState('')
  const [pending,setPending]=useState(false)
  const current=reply??deviceSync
  const enabled=current?.enabled===true
  const paused=current?.state==='account'||current?.state==='waiting'
  useEffect(()=>{
    if(paused||!enabled)setVisible('')
  },[paused,enabled])
  useEffect(()=>{
    if(deviceSync && reply?.enabled===deviceSync.enabled) setReply(null)
  },[deviceSync,reply])
  useEffect(()=>{
    function receive({data}){
      const result=data?.deviceSync
      if(!result)return
      setPending(false)
      setError(result.error||'')
      if(result.error)return
      setReply({enabled:result.enabled,checked:result.checked,state:result.state})
      setVisible(result.code||'')
      setEntered('')
      setSetup(false)
    }
    bridge.addEventListener('message',receive)
    return ()=>bridge.removeEventListener('message',receive)
  },[bridge])
  useEffect(()=>{
    if(!pending)return
    const timer=setTimeout(()=>{setPending(false);setError('窗口未响应，请重新打开设置查看同步状态。')},6000)
    return ()=>clearTimeout(timer)
  },[pending])
  function send(op,code=''){
    if(pending)return
    setPending(true)
    setError('')
    setVisible('')
    try {bridge.postMessage({id:5,action:'sync.control',op,code})}
    catch {setError('无法连接桌面窗口。');setPending(false)}
  }
  function toggle(on){
    if(pending)return
    setError('');setEntered('');setVisible('')
    if(!on&&enabled)send('off')
    else setSetup(on)
  }
  const state=current?.state
  const description=state==='invalid'?'配对信息无法读取。请清除后重新配对。':
    !enabled?'仅在你确认配对后，同步同一账号的额度和今日用量。':
    state==='account'?'账号已变化，同步已暂停。':state==='offline'?'同步暂时中断，稍后自动重试。':
    state==='connecting'?'已配对，正在等待同步。':
    state==='ok'?'上次同步 '+clock(current.checked)+' · 约每 10 分钟更新':'正在等待可核实的本机额度回报。'
  return <>
    <SwitchRow key={String(enabled||setup)+String(pending)+error} label="多设备同步" icon={Laptop}
      checked={enabled||setup} description={description} onChange={toggle}/>
    {state==='invalid'&&<div className="sync-actions"><button onClick={()=>send('off')}>清除本机配对</button></div>}
    {(setup||enabled)&&<div className="device-sync">
      {setup&&!enabled?<div>
        <p>仅发送加密的额度比例、重置时间、积分余额及今天的本机批数和输出量。服务器只保留每台设备最近一份记录，7 天未更新后删除。</p>
        <div className="sync-actions"><button disabled={pending} onClick={()=>send('create')}>创建同步组</button></div>
        <label>已有配对码
          <input aria-label="其他设备的配对码" type="password" autoComplete="off" placeholder="粘贴其他设备的配对码"
            value={entered} onChange={e=>setEntered(e.target.value.trim())}/>
        </label>
        <div className="sync-actions">
          <button disabled={pending||!/^[A-Za-z0-9_-]{40}$/.test(entered)} onClick={()=>send('join',entered)}>加入同步组</button>
          <button disabled={pending} onClick={()=>toggle(false)}>取消</button>
        </div>
      </div>:<>
        {visible&&!paused&&<label>仅限自己的设备使用，请勿分享或截图
          <textarea aria-label="本组配对码" readOnly rows={2} spellCheck={false}
            value={visible} onFocus={e=>e.target.select()}/>
        </label>}
        <div className="sync-actions">
          {visible?<button onClick={()=>setVisible('')}>隐藏配对码</button>:
            <button disabled={pending||paused} onClick={()=>send('show')}>显示配对码</button>}
          <button disabled={pending||paused||recentlySynced(current)} onClick={()=>send('refresh')}>立即同步</button>
        </div>
        <p>在「订阅额度」查看合计。关闭会删除此设备的配对，不影响其他设备。</p>
      </>}
    </div>}
    {error&&<p role="alert">{error}</p>}
  </>
}

function recentlySynced(sync) {
  return sync?.checked && Date.now()/1000-sync.checked<30
}

export function AlertPanel({center,jump,failed,appearance,setAppearance}) {
  const {prefs,updatePrefs,setOpen,muted,now,error,desktop,current,recent}=center
  const [settings,setSettings]=useState(center.open==='settings'||(!current.length&&!recent.length&&!failed))
  const [filters,setFilters]=useState({query:'',onlyPins:false})
  function switchView(value,e) {
    e.currentTarget.closest('dialog').scrollTop=0
    setSettings(value)
  }
  const tabs=<Segments label="提醒视图" className="alert-views" value={settings} onChange={switchView}
    options={[[false,'提醒记录'],[true,'提醒设置']]}/>
  return <Dialog title="提醒与偏好" actions={tabs} variant="alert-panel" close={()=>setOpen(false)}>
    {error&&<p role="alert">{error}</p>}
    {!settings?<AlertLog {...{center,jump,failed,filters,setFilters}}/>:<div className="alert-options">
      <Appearance value={appearance} setValue={setAppearance}/>
      {(desktop||document.getElementById('root').dataset.live!=='1')&&<MiniSettings {...{prefs,updatePrefs,desktop}}/>}
      {desktop&&!center.platform&&<div className="limits close-setting">
        <label>关闭主窗口时
          <select value={prefs.closeAction??'ask'} onChange={e=>updatePrefs({closeAction:e.target.value})}>
            <option value="ask">每次询问</option>
            <option value="tray">最小化到托盘并显示悬浮窗</option>
            <option value="exit">直接退出</option>
          </select>
        </label>
      </div>}
      {desktop&&<div className="alert-channels">
        <SwitchRow icon={RefreshCcw} label="自动检查更新" description="启动时和之后每小时自动检查并下载新版。重启前会请你确认。"
          checked={prefs.autoCheck!==false} onChange={autoCheck=>updatePrefs({autoCheck})}/>
        {document.getElementById('root').dataset.activity==='1'&&
          <SwitchRow key={error||'activity'} icon={ChartNoAxesColumn} label="参与设备统计"
            description={activityInfo+'关闭不影响预告。'} checked={prefs.shareActivity===true}
            onChange={shareActivity=>updatePrefs({shareActivity})}/>}
        {document.getElementById('root').dataset.sync==='1'&&
          <SyncSettings bridge={center.bridge} deviceSync={center.deviceSync}/>}
      </div>}
      <h3>提醒方式
        <button onClick={()=>updatePrefs({muteUntil:muted?0:now+3600})}>
          {muted?'取消静音 · 至 '+clock(prefs.muteUntil):'静音 1 小时'}</button>
      </h3>
      <div className="alert-channels">
        <SwitchRow icon={PanelTop} label="窗口内横幅" description="主窗和悬浮窗内提示 7 秒"
          checked={prefs.banner!==false} onChange={banner=>updatePrefs({banner})}/>
        {desktop&&<SwitchRow icon={Monitor} label={center.platform==='linux'?'系统通知':center.platform==='macos'?'Mac 通知':'Windows 通知'} description="仅显示类型，悬浮窗可见时不弹出"
          checked={prefs.system} onChange={system=>updatePrefs({system})}/>}
        <SwitchRow icon={Star} label="仅收藏任务弹出提醒"
          description={prefs.pinnedOnly&&!prefs.pins.length?'还没有收藏任务。点击任务旁的星标后即可收到弹出提醒。':
            '其他任务仍保留提醒记录。额度、整体降速和本机风险照常提醒。'}
          checked={prefs.pinnedOnly} onChange={pinnedOnly=>updatePrefs({pinnedOnly})}/>
      </div>
      <p>{muted?'静音期间暂停横幅和系统通知，仍保留提醒记录。':'静音只暂停横幅和系统通知，提醒仍可在窗口中查看。'}</p>
      <h3>提醒类型</h3>
      <div className="alert-kinds">{Object.entries(categories).map(([id,text])=>
        (id!=='account'||center.windows)&&(desktop||!deviceKinds.includes(id))&&<SwitchRow key={id} label={text} checked={!prefs.disabled.includes(id)} onChange={value=>center.enable(id,value)}/>
      )}</div>
      <div className="limits">
        <label>无输出超过 <select value={prefs.stall} onChange={e=>updatePrefs({stall:Number(e.target.value)})}>
          {[1,3,5,10,15,30].map(v=><option key={v} value={v}>{v} 分钟</option>)}</select></label>
        <label>余量不高于 <select value={prefs.low} onChange={e=>updatePrefs({low:Number(e.target.value)})}>
          {[5,10,15,20,30].map(v=><option key={v} value={v}>{v}%</option>)}</select></label>
      </div>
      {!failed&&<div aria-live="polite"><AlertList items={current.filter(e=>e.kind==='low')} jump={jump}/></div>}
      <p>无输出提醒会跳过正在运行工具或等待确认的任务。额度恢复以同一账号的新回报为准。</p>
      <p>同一轮在 10 分钟内压缩至少 3 次且用量继续增加时，提醒一次。已知的手动压缩不计入，任务会继续运行。</p>
      <div className="limits"><label>实时布局 <select value={prefs.density} onChange={e=>updatePrefs({density:e.target.value})}>
        <option value="auto">随窗口调整</option><option value="dense">紧凑</option><option value="full">展开</option>
      </select></label></div>
    </div>}
  </Dialog>
}

function MiniSettings({prefs,updatePrefs,desktop}){
  const percent=prefs.miniTransparency??0
  const label=percent?percent+'%':'不透明'
  return <div className="mini-settings">
    <div className="mini-style-setting">悬浮窗样式
      <Segments label="悬浮窗样式" value={prefs.miniSize??'standard'} onChange={miniSize=>updatePrefs({miniSize})}
        options={miniStyles}/>
    </div>
    <label>悬浮窗透明度
      <input type="range" min="0" max="60" step="10" value={percent} aria-label="悬浮窗透明度"
        aria-valuetext={label} onChange={e=>updatePrefs({miniTransparency:Number(e.target.value)})}/>
      <span>{label}</span>
    </label>
    <SwitchRow label="悬浮窗始终置顶" checked={prefs.miniPinned!==false}
      description={desktop?null:'此处仅预览开关，置顶在桌面版生效。'}
      onChange={miniPinned=>updatePrefs({miniPinned})}/>
  </div>
}
