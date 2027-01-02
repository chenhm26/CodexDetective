import { useEffect, useRef, useState } from 'react'
import { FolderOpen, RefreshCw, ShieldAlert, ShieldCheck } from 'lucide-react'
import { CopyAction } from './DiagnosticControls.jsx'
import { SwitchRow } from './Controls.jsx'
import { Dialog } from './Dialog.jsx'
import { storageSize } from './alerts.mjs'

let serial=50000
const dateTime=stamp=>stamp?new Date(stamp*1000).toLocaleString('zh-CN',{hour12:false}):'—'

function useDiagnostic(center,topic){
  const {bridge,health,setHealth}=center
  const [status,setStatus]=useState(health[topic])
  const [error,setError]=useState('')
  // Cached results can be shown immediately, but actions need the initial inspection.
  const [busy,setBusy]=useState(true)
  const [message,setMessage]=useState('')
  const pending=useRef(null)
  function request(op,fields={}){
    if(pending.current)return
    const id=++serial
    setBusy(true)
    setError('')
    setMessage('')
    function fail(){
      clearTimeout(pending.current.timer)
      pending.current=null
      setError('无法确认操作结果，请重新检查。')
      setBusy(false)
    }
    pending.current={id,op,timer:setTimeout(fail,15000)}
    try{bridge.postMessage({id,action:topic+'.'+op,...fields})}
    catch{fail()}
  }
  useEffect(()=>{
    if(!health[topic]||pending.current)return
    setStatus(health[topic])
    const next=health[topic]
    if(next.state!==status?.state||next.enabled!==status?.enabled||next.revision!==status?.revision)setMessage('')
  },[health,topic])
  useEffect(()=>{
    function receive({data}){
      if(!pending.current||data?.id!==pending.current.id)return
      const {timer,op}=pending.current
      clearTimeout(timer)
      pending.current=null
      setBusy(false)
      const error=data.error||data.result?.error
      if(error){setError(error);return}
      if(op==='open')return
      setStatus(data.result)
      setHealth(old=>({...old,[topic]:data.result}))
      const notes={enable:'已开启本机备份。',disable:'已停止备份，已有版本仍保留。',
        restore:'已恢复配置。重新打开 Codex 后检查设置是否生效。',undo:'已撤销恢复，配置已回到恢复前的状态。'}
      setMessage(notes[op]||'')
    }
    bridge.addEventListener('message',receive)
    const timer=setTimeout(()=>request('inspect'),0)
    return ()=>{
      clearTimeout(timer)
      clearTimeout(pending.current?.timer)
      bridge.removeEventListener('message',receive)
    }
  },[bridge,topic,setHealth])
  return {status,error:error||status?.error||health.error,busy,request,message}
}

function Refresh({busy,request}){
  return <button disabled={busy} onClick={()=>request('inspect')}><RefreshCw/>{busy?'正在检查…':'重新检查'}</button>
}

export function StoragePanel({center}){
  const {status,busy,error,request}=useDiagnostic(center,'disk')
  const enabled=!center.prefs.disabled.includes('disk')
  return <section aria-label="磁盘空间" className="diagnostic">
    <div className="issue-heading"><h2>磁盘空间</h2><Refresh {...{busy,request}}/></div>
    <SwitchRow label="监控磁盘增长" checked={enabled} onChange={on=>center.enable('disk',on)}/>
    <p className="rule-limit">{enabled?'每分钟检查一次，比较最近 10 分钟的变化。':'自动检查已关闭。你仍可手动查看当前占用。'}
      只读取文件信息，保留数据库、日志和所有其他文件。</p>
    {(error||center.error)&&<p role="alert" className="warning">{error||center.error}</p>}
    {!status&&!error&&<p role="status">正在检查本机目录…</p>}
    {status&&<>
      <p className="rule-limit">上次检查 {dateTime(status.at)}</p>
      {!status.rows.length&&<p>没有找到可统计的本机目录。</p>}
      <ul className="storage-list">{status.rows.map(row=><li key={row.key}>
        <div><strong>{row.label}</strong>
          {row.unavailable?<p>目录不可读、层级过深或文件过多，本次未统计。</p>:<>
            {row.risk&&<div className="warning" role="status">占用持续增长，所在磁盘的可用空间也在减少。</div>}
            <div className="storage-measures">
              <span>占用 {storageSize(row.size)}</span>
              <span>{row.growth==null?'等待下次采样':'近 '+Math.max(1,Math.round(row.seconds/60))+' 分钟 '+
                (row.growth>0?'+':'')+storageSize(row.growth)}</span>
              <span>磁盘剩余 {storageSize(row.free)} / {storageSize(row.total)}</span>
            </div>
            {row.modified&&<small>最后写入 {dateTime(row.modified)}</small>}
          </>}
        </div>
        {!row.unavailable&&<button disabled={busy} aria-label={'打开目录 '+row.label}
          onClick={()=>request('open',{location:row.key})}><FolderOpen/>打开目录</button>}
      </li>)}</ul>
    </>}
    <details><summary>什么时候提醒？</summary>
      <p>连续两次采样间隔内，目录占用都在增加且同一磁盘的剩余空间都在减少，累计增加达到 256 MiB 时提醒。剩余空间不超过 2 GiB 时，提醒线降为 64 MiB。</p>
      <p>只检查本机已有的常用位置。Git 仅检查用户主目录和最近最多 8 个项目根目录的临时包。跟踪文件也可能来自其他应用。请勿单独删除数据库的 WAL 文件。</p>
    </details>
  </section>
}

const titles={enable:'开启本机备份？',disable:'停止本机备份？',restore:'恢复配置文件？',undo:'撤销上次恢复？'}
const actions={enable:'开启备份',disable:'停止备份',restore:'确认恢复',undo:'确认撤销'}
function changesText(version){
  if(version.same)return '与当前配置相同'
  const c=version.changes
  return c?'一级设置将新增 '+c.added+' 项、移除 '+c.removed+' 项、更改 '+c.changed+' 项。':
    '当前配置无法比较，将用备份替换整个文件。'
}

function ConfigConfirmation({preview,close,confirm}){
  const [exited,setExited]=useState(false)
  const {op,status,version}=preview
  const writing=op==='restore'||op==='undo'
  return <Dialog title={titles[op]} variant="config-confirm" close={close}>
    {op==='enable'&&<>
      <p>侦探姬会在本机加密保存用户目录下完整的 config.toml，最多保留 3 个不同版本和 1 份撤销副本。配置里可能包含密钥或请求头。</p>
      <p>只备份语法通过且至少 30 秒未修改的非空配置。不会复制登录文件或项目配置，也不会上传备份。</p>
    </>}
    {op==='disable'&&<p>停止自动检查和备份。已保存的版本和撤销副本会留在本机。</p>}
    {op==='restore'&&<>
      <p>将用 {dateTime(version.at)} 的备份{status.state==='missing'?'创建':'替换'}用户配置 config.toml，包含其中的连接、权限和其他设置。</p>
      <p>{changesText(version)} 配置值已隐藏。恢复前会保留当前状态，替换上次的撤销副本。</p>
    </>}
    {op==='undo'&&<p>将把用户配置 config.toml 恢复到 {dateTime(status.undoAt)} 操作前的状态。
      {status.undoRemoves?'当时没有配置文件，本次会移除刚恢复的文件。':'之前存在的语法错误也会恢复。'}</p>}
    {writing&&<label className="confirm-exit"><input type="checkbox" checked={exited}
      onChange={e=>setExited(e.target.checked)}/>我已退出 Codex 桌面版和命令行</label>}
    <div className="tool-actions">
      <button className="secondary" onClick={close}>取消</button>
      <button className="primary" disabled={writing&&!exited} onClick={confirm}>{actions[op]}</button>
    </div>
  </Dialog>
}

function ConfigHelp({status,busy,request}){
  const invalid=status.state==='invalid'
  const text='Codex 用户配置 config.toml\n'+status.message
  return <div className="config-help">
    <p><strong>目前没有可恢复版本。</strong>请先保留原文件，再检查 config.toml 或使用自己的备份。</p>
    <div className="config-actions">
      <button type="button" className="button button-fill" disabled={busy} onClick={()=>request('open')}>
        <FolderOpen aria-hidden="true"/>打开配置所在文件夹
      </button>
      {invalid&&<CopyAction key={text} label="复制错误说明" text={text} success="已复制错误说明，未包含配置值。"/>}
    </div>
    <p className="rule-limit">只备份格式正确的非空配置，无法补回之前的内容。</p>
  </div>
}

function BackupSettings({status,busy,error,setPreview}){
  const unavailable=status.state==='unavailable'
  return <div className="rule-result"><div>
    <h3>本机备份{status.enabled?'已开启':'未开启'}</h3>
    <small>{unavailable?'暂时无法备份或恢复。文件恢复正常后会继续备份。':
      status.enabled?'每分钟检查一次，最多保留 3 个不同版本。':'仅在你开启后保存加密备份。'}</small>
    {status.enabled&&!status.settled&&status.state==='valid'&&<p>文件刚修改，等待写入完成后再备份。</p>}
  </div>
    <button type="button" className={status.enabled?'button':'button button-fill'} disabled={busy||(!unavailable&&!!error)}
      onClick={()=>setPreview({op:status.enabled?'disable':'enable',status})}>
      {status.enabled?'停止备份':'开启备份'}</button>
  </div>
}

export function ConfigPanel({center}){
  const {status,busy,error,request,message}=useDiagnostic(center,'config')
  const [preview,setPreview]=useState(null)
  const valid=status?.state==='valid'
  const unavailable=status?.state==='unavailable'
  const noBackup=['invalid','empty'].includes(status?.state)&&!status.versions?.length
  const backup=<BackupSettings {...{status,busy,error,setPreview}}/>
  const Icon=valid?ShieldCheck:ShieldAlert
  function confirm(){
    const {op,status,version}=preview
    setPreview(null)
    request(op,{revision:status.revision,confirm:true,...(version?{selection:version.id}:{})})
  }
  return <section aria-label="配置文件" className="diagnostic">
    <div className="issue-heading">
      {noBackup?<div className="account-advice warning" role="status"><Icon/>{status.message}</div>:<h2>用户配置</h2>}
      <Refresh {...{busy,request}}/>
    </div>
    {!noBackup&&<p className="rule-limit">只检查 Codex 全局目录中的 config.toml。保留项目配置和登录文件。</p>}
    {error&&<p role="alert" className="warning">{error}</p>}
    {message&&<p role="status">{message}</p>}
    {status?.state==='stopped'&&<p>文件恢复正常后，点「重新检查」即可查看已有备份。</p>}
    {!status&&!error&&<p role="status">正在检查配置…</p>}
    {status?.revision&&<>
      {!noBackup&&<div className={'account-advice'+(valid?'':' warning')} role="status"><Icon/>{status.message}</div>}
      {noBackup&&<ConfigHelp {...{status,busy,request}}/>}
      {!unavailable&&<>
        {status.undo&&<div className="rule-result">
          <div>上次恢复 {dateTime(status.undoAt)}</div>
          <button type="button" className="button" disabled={busy||!!error} onClick={()=>setPreview({op:'undo',status})}>撤销恢复</button>
        </div>}
        {!noBackup&&<h3 className="backup-heading">可恢复的版本</h3>}
        {status.versions.length?<ul className="storage-list">{status.versions.map(v=>
          <li key={v.id}><div><strong>{dateTime(v.at)}</strong>
            <div>{v.observed?'语法通过，修改后有本机会话输出':'仅验证了 TOML 语法'}</div>
            <small>{changesText(v)}</small></div>
            <button disabled={busy||v.same||!!error} aria-label={'恢复 '+dateTime(v.at)}
              onClick={()=>setPreview({op:'restore',status,version:v})}>恢复…</button>
          </li>)}</ul>:!noBackup&&<p>还没有可用备份。{!valid&&'请先保留原文件，按上面的提示检查内容，或使用你自己的备份。'}</p>}
        {!!status.versions.length&&<p className="rule-limit">配置值始终隐藏。恢复需要你确认并退出 Codex。当前文件修改后，不能撤销上次恢复。</p>}
      </>}
      {noBackup?<details><summary>预防再次发生 · 备份{status.enabled?'已开启':'未开启'}</summary>{backup}</details>:backup}
    </>}
    {preview&&<ConfigConfirmation {...{preview,confirm}} close={()=>setPreview(null)}/>}
  </section>
}
