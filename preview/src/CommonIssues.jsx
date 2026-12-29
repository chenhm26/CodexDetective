import { useEffect, useRef, useState } from 'react'
import { Button } from 'framework7-react'
import { Copy, RefreshCw, ShieldAlert, ShieldCheck } from 'lucide-react'
import { SwitchRow } from './Controls.jsx'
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

function AccountReading({account,watching}){
  if(!watching)return <p>监控已关闭。你仍可手动检查和修复 Codex 的浏览器保护规则。</p>
  if(!account)return <p role="status">正在读取本机账户状态…</p>
  if(account.state==='unsupported')return <p>仅支持当前 Windows 本地账户。未找到匹配的本机账户，无法监控。</p>
  if(account.state!=='local')return <p role="status" className="warning">无法确认本机账户状态。请暂停浏览器测试，等待读取恢复。</p>
  const {locked,failures,threshold,browser}=account
  const left=threshold>0&&failures!=null?threshold-failures:null
  const risk=!!account.item
  const Icon=risk?ShieldAlert:ShieldCheck
  const advice=locked?'账户已锁定。请暂停自动化测试，等待系统解锁或联系管理员。':
    risk?(left>0?'距锁定阈值还差 '+left+' 次。':'')+'请先暂停浏览器自动化测试，等账户未锁定且失败次数归零后再继续。':
    '当前没有密码验证失败记录。'
  return <>
    <dl className="account-values">
      <div><dt>本机账户</dt><dd>{locked?'已锁定':'未锁定'}</dd></div>
      <div><dt>密码验证失败</dt><dd>{failures==null?'未知':failures+' 次'}</dd></div>
      <div><dt>锁定阈值</dt><dd>{threshold==null?'未知':threshold===0?'未设置':threshold+' 次'}</dd></div>
    </dl>
    <div className={'account-advice'+(risk?' warning':'')} role="status"><Icon/>{advice}</div>
    {risk&&<p>{browser?'Windows 登录失败记录中出现了 '+browser+'，无法确认是否由 Codex 启动。':
      '尚未确认失败来源。仅凭次数无法判断是否与浏览器或 Codex 有关。'}</p>}
  </>
}

function RuleConfirmation({preview,close,confirm}){
  const undo=preview.state==='installed'
  const action=undo?'撤销':'添加'
  return <Dialog title={action+'浏览器保护规则？'} variant="rules-confirm" close={close}>
    <p>Codex 全局目录中的 <strong>{preview.file}</strong>
      {undo?(preview.delete?' 只含以下规则，撤销后会删除此文件。':' 将移除以下规则，保留其他内容。'):
        preview.create?' 将创建并写入以下规则。':' 将追加以下规则，原有内容保持不变。'}</p>
    <ul>{preview.rule.split('\n').filter(line=>line.startsWith('- ')).map(line=>
      <li key={line}>{line.slice(2)}</li>)}</ul>
    <p>更改适用于后续 Codex 会话。当前测试会继续运行，Windows 密码和锁定策略保持不变。</p>
    <div className="tool-actions">
      <button className="secondary" onClick={close}>取消</button>
      <button className="primary" onClick={()=>confirm(undo?'undo':'apply',preview.revision)}>
        {undo?'确认撤销':'确认修复'}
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
    installed?(op==='apply'?'已添加保护规则。':'已找到侦探姬添加的规则。')+'新开 Codex 会话后生效。':
    state==='existing'?'已找到相似的自定义保护规则。侦探姬会保留原文，不重复添加。':
    op==='undo'?'已撤销本次添加的保护规则。':
    risk?'要为后续 Codex 会话添加浏览器保护规则吗？':'未找到浏览器保护规则，可提前添加。')
  return <section className="browser-rules" aria-label="浏览器自动化保护">
    <div className="issue-heading">
      <h3>浏览器自动化保护</h3>
      <button disabled={!result} onClick={()=>request('inspect')}><RefreshCw/>重新检查</button>
    </div>
    <p>部分 Chromium 版本在使用新配置启动时可能触发 Windows 密码验证。反复启动浏览器可能导致账户锁定。</p>
    <p>保护规则会要求 Codex 优先复用 Playwright 的 Headless Shell，检测到异常时停止自己的测试。</p>
    <div className="rule-result">
      <div>
        {file&&<small>Codex 全局目录 / {file}</small>}
        <p role="status" className={error?'warning':''}>{message}</p>
      </div>
      {(installed||state==='available')&&<Button type="button" fill={!installed} onClick={()=>setPreview(result)}>
        {installed?'撤销修复':'一键修复'}
      </Button>}
    </div>
    <p className="rule-limit">规则无法强制拦截浏览器、解锁账户或清零失败次数。项目指令和现有测试脚本可能影响执行。</p>
    {preview&&<RuleConfirmation preview={preview} close={()=>setPreview(null)}
      confirm={(op,revision)=>{setPreview(null);request(op,revision)}}/>}
  </section>
}

function PauseAdvice(){
  const [message,setMessage]=useState('')
  const instruction='请立即暂停当前任务的浏览器自动化测试，不要自动重试或关闭我的浏览器。只读核对本机 Windows 账户是否锁定及密码验证失败次数，并报告结果。'
  async function copy(){
    try{
      await navigator.clipboard.writeText(instruction)
      setMessage('已复制，请粘贴到正在测试的 Codex 会话。')
    }catch{setMessage('无法访问剪贴板，请手动复制上面的文字。')}
  }
  return <section className="pause-advice">
    <h3>正在运行浏览器测试？</h3>
    <p>{instruction}</p>
    <button onClick={copy}><Copy/>复制给当前会话</button>
    <span role="status">{message}</span>
  </section>
}

export function CommonIssues({center}){
  const {account,watching,enable,bridge,error}=center
  return <article className="common-issues">
    <section aria-label="Windows 账户锁定风险">
      <div className="issue-heading">
        <h2>Windows 账户锁定风险</h2>
        <SwitchRow label="监控并提醒" checked={watching} onChange={on=>enable('account',on)}/>
      </div>
      {error&&<p className="warning" role="alert">{error}</p>}
      <AccountReading {...{account,watching}}/>
    </section>
    <Protection bridge={bridge} risk={!!account?.item}/>
    {account?.item&&<PauseAdvice/>}
    <details>
      <summary>侦探姬如何检查？</summary>
      <p>开启后约每 2 秒读取一次当前本机账户的失败次数、锁定状态和锁定阈值。出现失败或锁定时，如有权限，会核对最近 2 分钟内的 Windows 登录失败记录。</p>
      <p>首次发现风险时会提醒。距锁定阈值还差 2 次或更少、系统确认账户锁定时会再次提醒。检查结果仅在本机内存中使用。关闭监控会停止检查，已添加的 Codex 规则会保留。</p>
    </details>
  </article>
}
