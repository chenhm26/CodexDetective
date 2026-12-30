import { Fragment, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { Button } from 'framework7-react'
import { Activity, Box, ChevronRight, CircleCheck, CircleHelp, FileCog, FileText, FolderGit2, GitBranch,
  HardDrive, History, Languages, Plug, RefreshCw, Repeat2, ShieldAlert, ShieldCheck,
  SlidersHorizontal, TriangleAlert, Wifi } from 'lucide-react'
import { SwitchRow } from './Controls.jsx'
import { CopyAction, Disclosure } from './DiagnosticControls.jsx'
import { accountAdvice, checkSummary, diagnosticRows } from './diagnostics.mjs'
import { DiagnosticDetails, ProtectionOptions, useLocalRequest } from './DiagnosticDetails.jsx'
import { StoragePanel, ConfigPanel } from './HealthPanel.jsx'
import { Dialog } from './Dialog.jsx'
import './common-issues.css'

let nextID=100

// Only the native host selects the active file and supplies the fixed text.
function useBrowserRules(bridge){
  const [result,setResult]=useState(null)
  const pending=useRef(null)
  function request(op,revision){
    if(pending.current)return
    const id=++nextID
    setResult(null)
    function fail(){
      clearTimeout(pending.current.timer)
      pending.current=null
      setResult({error:'桌面窗口未响应，请重新检查规则。'})
    }
    pending.current={id,op,timer:setTimeout(fail,10000)}
    const fields=op==='inspect'?{}:{confirm:true,revision}
    try{bridge.postMessage({id,action:'window.rules.'+op,...fields})}
    catch{fail()}
  }
  useEffect(()=>{
    function receive({data}){
      if(!pending.current||data?.id!==pending.current.id)return
      const {timer,op}=pending.current
      clearTimeout(timer)
      pending.current=null
      setResult(data.error?{error:data.error}:{...data.result,op})
    }
    bridge.addEventListener('message',receive)
    const open=setTimeout(()=>request('inspect'),0)
    return ()=>{
      bridge.removeEventListener('message',receive)
      clearTimeout(open)
      clearTimeout(pending.current?.timer)
    }
  },[bridge])
  return {result,request}
}

const pauseInstruction='请立即暂停当前任务的浏览器自动化测试，不要自动重试或关闭我的浏览器。只读核对本机 Windows 账户是否锁定及密码验证失败次数，并报告结果。'

function AccountReading({account,watching}){
  if(!watching)return <p>监控已关闭。仍可手动管理保护规则。</p>
  if(!account)return <p role="status">正在读取本机账户状态…</p>
  if(account.state==='unsupported')return <p>仅支持 Windows 本地账户。未找到匹配的账户，无法监控。</p>
  const unknown=account.state!=='local'
  if(!unknown&&!account.item)return <p role="status">账户未锁定，没有密码验证失败记录。</p>
  const {locked,threshold}=account
  const title=unknown?'无法确认本机账户状态':locked?'Windows 账户已锁定':
    threshold===0?'Windows 密码验证失败':'Windows 账户可能被锁定'
  return <>
    <div className="account-advice warning" role="status">
      <ShieldAlert aria-hidden="true"/><div><h3>{title}</h3>
        {unknown?'请等待账户状态恢复。':accountAdvice(account)}
      </div>
    </div>
    <p>请先暂停 Codex 的浏览器测试，等账户未锁定且失败次数归零后再继续。</p>
    <CopyAction primary label="复制暂停指令" text={pauseInstruction}
      hint="请粘贴到正在测试的 Codex 会话并发送。"
      success="已复制，请粘贴到正在测试的 Codex 会话并发送。"/>
  </>
}

function AccountDetails({account,watching}){
  const {locked,failures,threshold,browser}=account??{}
  return <details>
    <summary>查看检测详情</summary>
    {watching&&account?.state==='local'&&<>
      <dl className="account-values">
        <div><dt>本机账户</dt><dd>{locked?'已锁定':'未锁定'}</dd></div>
        <div><dt>密码验证失败</dt><dd>{failures==null?'未知':failures+' 次'}</dd></div>
        <div><dt>锁定阈值</dt><dd>{threshold==null?'未知':threshold===0?'未设置':threshold+' 次'}</dd></div>
      </dl>
      {account.item&&<p>{browser?'登录失败记录中出现了 '+browser+'，无法确认是否由 Codex 启动。':
        '尚未确认失败来源。仅凭次数无法判断是否与浏览器或 Codex 有关。'}</p>}
    </>}
    <p>侦探姬只读取账户状态，无法解锁账户或清零失败次数。</p>
    <p>开启监控后每 2 秒读取一次账户状态。发现失败或锁定时，如有权限，会核对最近 2 分钟的 Windows 登录失败记录。</p>
    <p>首次发现风险、距锁定还差 2 次或更少、确认锁定时分别提醒。关闭监控后保留已添加的规则和启动检查。</p>
  </details>
}

function RuleConfirmation({preview,close,confirm}){
  const undo=preview.state==='installed'
  return <Dialog title={(undo?'移除':'添加')+'浏览器保护规则？'} variant="rules-confirm" close={close}>
    <p>只影响新开的 Codex 会话。不会暂停当前测试、解锁账户或清零失败次数。</p>
    <p>Codex 全局目录中的 <strong>{preview.file}</strong>
      {undo?(preview.delete?' 只含这组规则，移除后会删除此文件。':' 将移除这组规则，保留其他内容。'):
        preview.create?' 将创建并写入保护规则。':' 将追加保护规则，保留原有内容。'}</p>
    <details>
      <summary>查看完整规则</summary>
      <pre>{preview.rule}</pre>
    </details>
    <div className="tool-actions">
      <button className="secondary" onClick={close}>取消</button>
      <button className="primary" onClick={()=>confirm(undo?'undo':'apply',preview.revision)}>
        {undo?'确认移除':'添加规则'}
      </button>
    </div>
  </Dialog>
}

function Protection({bridge,risk}){
  const {result,request}=useBrowserRules(bridge)
  const [preview,setPreview]=useState(null)
  const {state,file,error,op}=result??{}
  const installed=state==='installed'
  const message=error||(!result?'正在核对 Codex 全局规则…':
    installed?(op==='apply'?'已添加新会话保护。':'新会话保护规则已添加。')+(risk?'当前账户仍有风险。':''):
    state==='existing'?'已有自定义保护规则，保留原文。':
    op==='undo'?'已移除侦探姬添加的保护规则。':'尚未添加保护规则。')
  return <section className="browser-rules" aria-label="浏览器自动化保护">
    <div className="issue-heading">
      <h3>浏览器自动化保护</h3>
      <button disabled={!result} onClick={()=>request('inspect')}><RefreshCw/>检查规则</button>
    </div>
    <p>建议 Codex 在新会话中复用测试浏览器，遇到验证失败时暂停测试。</p>
    <div className="rule-result">
      <div>
        {file&&<small>Codex 全局目录 / {file}</small>}
        <p role="status" className={error?'warning':''}>{message}</p>
      </div>
      {(installed||state==='available')&&<Button type="button" fill={!installed} onClick={()=>setPreview(result)}>
        {installed?'移除保护规则':'为新会话添加保护'}
      </Button>}
    </div>
    <p className="rule-limit">规则无法强制停止当前测试、解锁账户或清零失败次数。</p>
    {preview&&<RuleConfirmation preview={preview} close={()=>setPreview(null)}
      confirm={(op,revision)=>{setPreview(null);request(op,revision)}}/>}
  </section>
}

function AccountPanel({center}){
  const {account,watching,enable,bridge,error}=center
  return <>
    <section aria-label="Windows 账户锁定风险">
      <AccountReading {...{account,watching}}/>
      <SwitchRow label="监控并提醒" checked={watching} onChange={on=>enable('account',on)}/>
      {error&&<p className="warning" role="alert">{error}</p>}
    </section>
    <Disclosure title="预防再次发生">
      <Protection bridge={bridge} risk={watching&&!!account?.item}/>
      <ProtectionOptions topic="browser" center={center}/>
    </Disclosure>
    <AccountDetails {...{account,watching}}/>
  </>
}

const icons={compact:Repeat2,history:History,network:Wifi,disk:HardDrive,git:GitBranch,
  mcp:Plug,trees:FolderGit2,config:FileCog,rules:FileText,encoding:Languages,
  account:ShieldCheck,sandbox:Box}

function IssueRow({row,center,jump,first,last}){
  const {id,name,risk,status,unavailable}=row
  const expanded=center.issue===id
  const ref=useRef(null)
  const Icon=icons[id]
  useLayoutEffect(()=>{
    if(!expanded)return
    const button=ref.current
    button.focus({preventScroll:true})
    const row=button.parentElement
    const workspace=row.closest('.workspace')
    row.scrollIntoView({block:row.clientHeight>workspace?.clientHeight?'start':'nearest'})
  },[expanded])
  function fold(){
    center.setIssue(null)
    ref.current.focus({preventScroll:true})
    ref.current.scrollIntoView({block:'nearest'})
  }
  return <div className="issue-row" data-first={first||undefined} data-last={last||undefined} data-risk={risk||undefined}
    data-topic={id} data-unavailable={unavailable||undefined} onKeyDown={e=>{
      if(expanded&&e.key==='Escape'&&!e.target.closest('dialog')){e.preventDefault();fold()}
    }}>
    <button ref={ref} className="issue-toggle" aria-label={name} aria-expanded={expanded}
      aria-describedby={'status-'+id} aria-controls={expanded?'details-'+id:undefined}
      onClick={()=>expanded?fold():center.setIssue(id)}>
      <Icon aria-hidden="true"/><span>{name}</span>
      <small id={'status-'+id}>{risk?<TriangleAlert aria-hidden="true"/>:unavailable?<CircleHelp aria-hidden="true"/>:null}{status}</small>
      <ChevronRight aria-hidden="true" className="disclosure"/>
    </button>
    {expanded&&<div id={'details-'+id} className="issue-content">
      {id==='disk'?<StoragePanel center={center}/>:id==='config'?<ConfigPanel center={center}/>:
        id==='account'?<AccountPanel center={center}/>:<DiagnosticDetails {...{id,center,jump}}/>}
    </div>}
  </div>
}

export function CommonIssues({center,jump}){
  const {health,bridge,prefs}=center
  const {busy,error,send}=useLocalRequest(bridge)
  const [options,setOptions]=useState(false)
  const rows=diagnosticRows(center)
  const {risks,unavailable,first:missing,pending}=checkSummary(rows)
  const auto=!prefs.disabled.includes('diagnostic')
  const time=health.checks?.at
  const stamp=time?new Date(time*1000).toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit',hour12:false}):''
  const failed=!!(error||health.error||health.checks?.error)
  const waiting=busy||pending
  const Status=risks?ShieldAlert:failed||unavailable?CircleHelp:waiting||!time?Activity:CircleCheck
  const headline=risks?risks+' 项需要关注':failed?'检查未完成':unavailable?unavailable+' 项未能检查':
    waiting?'正在检查…':time?'暂无新提醒':auto?'本机检查':'按需检查'
  const subtitle=risks&&unavailable?unavailable+' 项未能检查':
    stamp?'上次检查 '+stamp:auto?'等待本机数据':'自动检查已关闭'
  function showMissing(){
    if(center.issue!==missing)return center.setIssue(missing)
    const target=document.getElementById('status-'+missing)?.parentElement
    target?.focus()
    target?.scrollIntoView({block:'nearest'})
  }
  const reading=<><strong>{headline}</strong><small>{subtitle}</small></>
  function refresh(){
    send('checks.refresh',{},data=>center.setHealth(data))
  }
  return <article className="common-issues">
    <div className="checks-bar">
      <div className="checks-status" role="status" data-risk={!!(risks||unavailable||failed)||undefined}>
        <Status aria-hidden="true"/>
        {missing?<button className="missing-link" onClick={showMissing}
          title="查看未能检查的项目">{reading}</button>:<div>{reading}</div>}
      </div>
      <button className="run-checks" disabled={busy} onClick={refresh}><RefreshCw/>{busy?'检查中…':'检查全部'}</button>
      <button aria-label="检查设置" title="检查设置" onClick={()=>setOptions(true)}><SlidersHorizontal/></button>
    </div>
    {(error||health.error||health.checks?.error)&&<p className="warning" role="alert">{error||health.error||health.checks?.error}</p>}
    <div className="diagnosis-list">
      {rows.map((row,index)=>{
        const first=rows[index-1]?.group!==row.group
        const last=rows[index+1]?.group!==row.group
        return <Fragment key={row.id}>
          {first&&!row.risk&&(!row.unavailable||!!risks)&&<h2>{row.group}</h2>}
          <IssueRow {...{row,first,last,center,jump}}/>
        </Fragment>
      })}
    </div>
    {options&&<Dialog title="检查设置" close={()=>setOptions(false)} variant="config-confirm checks-settings">
      <SwitchRow label="自动检查本机" checked={auto} onChange={on=>center.enable('diagnostic',on)}/>
      <p>每分钟检查近期项目、配置语法、会话索引、进程和连接异常。联网测试需单独确认。</p>
      <p>账户、磁盘、压缩提醒和备份由各自的开关控制。已在 Codex 中启用的钩子独立运行。</p>
      {center.error&&<p role="alert">{center.error}</p>}
      <div className="tool-actions"><button className="primary" onClick={()=>setOptions(false)}>完成</button></div>
    </Dialog>}
  </article>
}
