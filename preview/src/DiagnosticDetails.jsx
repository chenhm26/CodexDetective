import { useEffect, useRef, useState } from 'react'
import { Button } from 'framework7-react'
import { ChevronRight, FolderOpen, RefreshCw } from 'lucide-react'
import { Disclosure } from './DiagnosticControls.jsx'
import { Dialog } from './Dialog.jsx'
import { SwitchRow } from './Controls.jsx'

let serial=800000

export function useLocalRequest(bridge){
  const [result,setResult]=useState(null)
  const [error,setError]=useState('')
  const [busy,setBusy]=useState(false)
  const pending=useRef(null)
  useEffect(()=>{
    function receive({data}){
      const task=pending.current
      if(!task||task.id!==data?.id)return
      clearTimeout(task.timer)
      pending.current=null
      setBusy(false)
      if(data.error||data.result?.error||!data.result){
        setError(data.error||data.result?.error||'未能完成，请重新检查。')
        return
      }
      setResult(data.result)
      task.done?.(data.result)
    }
    bridge.addEventListener('message',receive)
    return ()=>{
      bridge.removeEventListener('message',receive)
      clearTimeout(pending.current?.timer)
      pending.current=null
    }
  },[bridge])
  function send(action,params={},done){
    if(pending.current)return
    const id=++serial
    setBusy(true)
    setError('')
    function fail(){
      if(pending.current?.id!==id)return
      clearTimeout(pending.current.timer)
      pending.current=null
      setError('未能确认结果，请重新检查。')
      setBusy(false)
    }
    pending.current={id,done,timer:setTimeout(fail,15000)}
    try{bridge.postMessage({id,action,...params})}catch{fail()}
  }
  return {result,busy,error,send}
}

const options={
  compact:{title:'连续压缩保护',enable:'设置自动停止',undo:'移除自动停止',
    note:'同一轮 10 分钟内自动压缩 3 次，第三次结束后停止本轮。手动压缩不计入。'},
  browser:{title:'浏览器启动前检查',enable:'设置启动检查',undo:'移除启动检查',
    note:'本机账户锁定、验证失败或状态未知时，拒绝能识别的浏览器启动命令。已运行的测试和脚本内部的启动可能不受影响。'},
  encoding:{title:'中文文件保护',enable:'添加编码规则',undo:'撤销编码规则',
    note:'让 Codex 先确认文件编码，保留原有换行和字节顺序标记。对新会话生效。'},
  mcp:{title:'可管理的 MCP 服务',note:'只列出全局配置中可单独调整的可选服务。停用后工具将不可用，已运行的进程不会被强制关闭。'}
}

function EditDialog({topic,status,choice,close,confirm,risk}){
  const hook=topic==='browser'||topic==='compact'
  const {undo,name,label}=choice
  const migrating=status.state==='legacy'&&!undo
  return <Dialog title={label+'？'} variant="config-confirm change-confirm" close={close}>
    <p>将{status.delete&&undo?'删除仅含此项的':status.create?'创建':'更新'} Codex 全局目录中的 <strong>{status.file}</strong>。</p>
    {topic==='mcp'?<p>{undo?'重新启用':'停用'} <strong>{name}</strong>，其他配置保持不变。重新打开 Codex 后核对工具状态。</p>:
      <p>{undo?'移除侦探姬添加的这一项，保留其他内容。':options[topic].note}</p>}
    {topic==='mcp'&&!undo&&<p>{risk&&'尚不能确认此服务引起了提醒。'}停用不会强制结束已运行的进程。</p>}
    {hook&&<>
      {migrating&&<><p>将替换旧版命令</p><code>{status.previousCommand}</code></>}
      <p>在 {topic==='browser'?'PreToolUse 执行前':'PostCompact 自动压缩后'}{undo?'移除':'调用'}以下命令</p>
      <code>{undo&&status.previousCommand?status.previousCommand:status.command}</code>
      {!undo&&<p>需在 Codex 的「设置 → Hooks」中审阅并信任。钩子超时、执行失败或工具不支持时，操作仍可能继续。</p>}
    </>}
    {status.rule&&<ul>{status.rule.split('\n').filter(l=>l.startsWith('- ')).map(l=><li key={l}>{l.slice(2)}</li>)}</ul>}
    <div className="tool-actions">
      <button className="secondary" onClick={close}>取消</button>
      <button className="primary" onClick={confirm}>{undo?'确认撤销':migrating?'确认更新':topic==='mcp'?'确认停用':'确认添加'}</button>
    </div>
  </Dialog>
}

export function ProtectionOptions({topic,center}){
  const {result:status,busy,error,send}=useLocalRequest(center.bridge)
  const [choice,setChoice]=useState(null)
  const [message,setMessage]=useState('')
  const {title,enable,undo,note}=options[topic]
  const hook=topic==='browser'||topic==='compact'
  const installed=status?.state==='installed'
  function inspect(){
    setMessage('')
    send('protection.inspect',{topic})
  }
  useEffect(()=>{
    if(topic==='browser')return
    const timer=setTimeout(inspect,0)
    return ()=>clearTimeout(timer)
  },[topic])
  function confirm(){
    const {undo,selection='default'}=choice
    setChoice(null)
    setMessage('')
    send(undo?'protection.undo':'protection.apply',{topic,confirm:true,revision:status.revision,selection},()=>{
      setMessage(topic==='mcp'?'服务配置已更新。重新打开 Codex 后核对状态。':undo?'已撤销。':hook?'已写入钩子配置。':'已添加规则，新会话生效。')
    })
  }
  return <div className="extra-protection">
    <div className="issue-heading">
      <h3>{title}</h3>
      <button type="button" onClick={inspect} disabled={busy} aria-label={topic==='browser'?'检查启动设置':'检查'+title}>
        {status||error?<RefreshCw/>:null}{busy?'请稍候…':!status&&!error?(topic==='browser'?'检查启动设置':'检查设置'):'刷新'}
      </button>
    </div>
    <p className="rule-limit">{note}</p>
    {error&&<p role="alert" className="warning">{error}</p>}
    {message&&<p role="status">{message}</p>}
    {installed&&hook&&<p>已配置，请在 Codex 的「设置 → Hooks」核对信任状态。</p>}
    {hook&&status?.state==='legacy'&&<>
      <p>旧版命令用到了已移除的 Python 文件。要继续自动停止，请更新命令，再到 Codex 的「设置 → Hooks」中审阅并信任。</p>
      <Button type="button" disabled={busy||!!error} outline className="migrate-hook"
        onClick={()=>setChoice({undo:false,label:'更新保护命令'})}>更新保护命令</Button>
      <button type="button" className="inline-operation" disabled={busy||!!error}
        onClick={()=>setChoice({undo:true,label:'移除旧命令'})}>移除旧命令</button>
    </>}
    {status?.state==='existing'&&<p>已有相似规则，保留原文。</p>}
    {status?.items?.length===0&&<p>未找到可单独调整的服务。可在 Codex 中输入 /mcp 核对。</p>}
    {status?.items?.map(item=><div className="service-row" key={item.selection}>
      <span>{item.name}</span>
      <button disabled={busy||!!error} aria-label={(item.paused?'恢复 ':'停用 ')+item.name}
        onClick={()=>setChoice({...item,undo:item.paused,label:item.paused?'恢复服务':'停用服务'})}>
        {item.paused?'恢复服务':'停用服务'}
      </button>
    </div>)}
    {['available','installed'].includes(status?.state)&&<Button type="button" disabled={busy||!!error} outline
      onClick={()=>setChoice({undo:installed,label:installed?undo:enable})}>{installed?undo:enable}</Button>}
    {choice&&<EditDialog {...{topic,status,choice,confirm}} risk={center.health.checks?.items?.[topic]?.risk} close={()=>setChoice(null)}/>}
  </div>
}

const advice={
  git:'仅统计 Codex 启动的 Git 和 Git LFS。空闲时仍持续忙碌，可检查是否误把用户主目录或大型生成目录当作项目。',
  trees:'项目副本是独立的 Git 工作树。请保存未提交的更改，结束相关任务后再从 Codex 归档。这里不会删除工作树。',
  network:'反复断开时，先核对服务状态，再检查代理是否支持 WebSocket。网页连通不代表会话能正常流式传输。',
  sandbox:'先暂停重试。旧版沙箱可能使用独立账户。请核对桌面版和命令行使用的配置目录，保留系统安全设置。',
  history:'先切换到「按时间排序」，再检查「设置 → 已归档的聊天」。切换账户、服务或 Windows／WSL 环境也会影响列表。',
  rules:'每个目录优先使用 AGENTS.override.md。项目规则按根目录到工作目录的顺序估算，默认上限 32 KiB。信任设置和其他指令会影响实际加载。',
  encoding:'Windows PowerShell 5.1 读取 UTF-8 文件时可能显示乱码。先核对原始编码，避免按错误内容改写。',
  compact:'Codex 会压缩较长的对话。同一轮 10 分钟内压缩至少 3 次且用量仍增长时提醒。请先核对任务进度。'
}

function ToolCheck({center,manual,request}){
  const {health,setHealth}=center
  const {result,busy,error,send}=request
  const info=manual?null:health.checks?.items?.mcp
  function check(){
    send('checks.inspect',{},checks=>setHealth(old=>old.checks?.at>checks.at?old:
      {...old,checks:{...checks,manual:true}}))
  }
  const reviewed=result&&result.at===health.checks?.at&&info
  return <div className="diagnostic-details">
    {manual?<p>自动检查已关闭，可手动复查。</p>:info?.unavailable?<p>暂时无法读取后台进程。</p>:info&&<>
      <p>检测到 {info.summary}，也可能来自其他任务。</p>
      {(info.risk||info.pending)&&<p>建议等任务结束 30 秒后再复查。</p>}
    </>}
    <button className="inline-operation" disabled={busy} onClick={check}>
      <RefreshCw/>{busy?'正在复查…':info?.risk||info?.pending?'稍后复查':'重新检查'}
    </button>
    {error?<p role="alert" className="warning">{error}</p>:reviewed&&!busy&&!info.unavailable&&
      <p role="status">{info.risk?'已复查，来源仍待确认。':info.pending?'已复查，仍需等待下一次采样。':'已复查，未发现持续的进程堆积。'}</p>}
    <Disclosure title="管理外部工具">
      <ProtectionOptions topic="mcp" center={center}/>
    </Disclosure>
  </div>
}

export function DiagnosticDetails({id,center,jump}){
  const {health,prefs,current,bridge}=center
  const checks=health.checks
  const info=checks?.items?.[id]
  const request=useLocalRequest(bridge)
  const {result,busy,error,send}=request
  const [confirm,setConfirm]=useState(false)
  const projects=checks?.projects??[]
  const compact=current.filter(item=>item.kind==='compact')
  const manual=!['compact','encoding'].includes(id)&&prefs.disabled.includes('diagnostic')&&!checks?.manual
  if(id==='mcp')return <ToolCheck {...{center,manual,request}}/>
  return <div className="diagnostic-details">
    {id==='compact'&&<>
      <SwitchRow label="频繁压缩时提醒" checked={!prefs.disabled.includes('compact')} onChange={on=>center.enable('compact',on)}/>
      {compact.map(item=><button className="visit-task" key={item.id} onClick={()=>jump(item)}>{item.detail}<ChevronRight/></button>)}
    </>}
    {manual?<p>自动检查已关闭。点「检查全部」获取当前结果。</p>:
      info?.lines?.map((line,i)=><p className="reading" key={i}>{line}</p>)}
    {!manual&&info?.unavailable&&<p>目前无法判断。可以稍后再点「检查全部」。</p>}
    {advice[id]&&<p className="rule-limit">{advice[id]}</p>}
    {['git','trees'].includes(id)&&!manual&&projects.map(item=>
      <button key={item.selection} className="inline-operation" disabled={busy}
        onClick={()=>send('checks.open',{selection:item.selection})}><FolderOpen/>打开 {item.name}</button>)}
    {id==='history'&&<button className="inline-operation" disabled={busy}
      onClick={()=>send('checks.find')}>{busy?'正在核对…':'查找本机会话'}</button>}
    {id==='network'&&<button className="inline-operation" disabled={busy}
      onClick={()=>setConfirm(true)}>{busy?'正在检查…':'检查连接'}</button>}
    {result?.lines?.map((line,i)=><p role="status" key={i}>{line}</p>)}
    {error&&<p role="alert" className="warning">{error}</p>}
    {options[id]&&<ProtectionOptions topic={id} center={center}/>}
    {confirm&&<Dialog title="联网检查连接？" variant="config-confirm" close={()=>setConfirm(false)}>
      <p>仅访问 chatgpt.com 网页和 status.openai.com 公开状态，无法验证中转站连接。对方会收到网络地址，不发送会话内容或登录信息。</p>
      <div className="tool-actions"><button className="secondary" onClick={()=>setConfirm(false)}>取消</button>
        <button className="primary" onClick={()=>{setConfirm(false);send('checks.probe',{confirm:true})}}>确认检查</button></div>
    </Dialog>}
  </div>
}
