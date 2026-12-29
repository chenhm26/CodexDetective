import { useEffect } from 'react'
import { Button } from 'framework7-react'
import { useModal } from './Dialog.jsx'
import { ArrowLeft, ChevronRight, CircleArrowDown, FileInput, FileSearch, Pin, Radio, ScanSearch, Wrench, X } from 'lucide-react'
import { sessionLabel } from './sessions.mjs'
import { CaptureGuide, captureLabel } from './CaptureGuide.jsx'
import { RawRecords } from './RawRecords.jsx'
import './tools.css'

const views={
  tools:['会话工具',Wrench],
  capture:['回包采集',Radio],
  records:['原始明细',FileSearch],
  import:['导入回包',FileInput],
  probe:['独立检测',ScanSearch],
}

export function ToolButtons({tools}) {
  const available=tools.updateVersion
  return <>
    <button className={'capture-entry'+(tools.active?' connected':'')} aria-label={captureLabel(tools)}
      title={tools.linux?'了解如何导入回包核对模型名':'查看回包采集状态和操作指引'} onClick={()=>tools.open('capture')}>
      <Radio/><span>{captureLabel(tools)}</span>
    </button>
    {tools.desktop&&<button className="desktop-tools" aria-label="会话工具"
      title={available?'会话工具 · 发现新版本 '+tools.update.version:'会话工具 · 会话明细、置顶与检查更新'}
      onClick={()=>tools.open('tools')}>
      {available?<CircleArrowDown className="new-version" aria-label="有新版本"/>:<Wrench/>}<span>会话工具</span>
    </button>}
  </>
}

const updateLabels={
  checking:'正在检查更新…',current:'已是最新版',unpublished:'暂无公开版本，请稍后再试。',
  unavailable:'新版本暂无适用的安装包。',failed:'检查失败，请检查网络后重试。',
}
const packages={
  'update.save':['下载安装包','从托盘退出侦探姬，再运行安装包。'],
  'update.zip':['下载免安装版','从托盘退出侦探姬，再解压到新目录。'],
  'update.deb':['下载 DEB','退出侦探姬，再用系统软件安装器打开 DEB 文件。'],
  'update.dmg':['下载 DMG','退出侦探姬，打开 DMG，将新版拖入「应用程序」。'],
}

export function SoftwareUpdate({tools:{update,busy,send}}) {
  const {state,actions,version,progress,saved,error}=update
  const checking=state==='checking'||busy==='update.check'
  const downloading=busy in packages
  const retry=['failed','unpublished','unavailable'].includes(state)
  const locked=checking||!!busy
  function actionButton(action,label) {
    return <Button key={action} type="button" disabled={locked} aria-disabled={locked}
      onClick={()=>{if(!locked)send(action)}}>{label}</Button>
  }
  return <section className="software-update" aria-label="软件更新">
    <div className="version-line">
      <span>Codex 侦探姬 0.2.31 · 非官方工具</span>
      {actionButton('update.check',checking?'正在检查…':retry?'重试':'检查更新')}
    </div>
    <div role="status">
      {downloading?<span>{progress==null?'请选择保存位置…':'正在下载并校验 '+progress+'%'}</span>:
        saved?<span>已校验并保存 {version}。{packages[saved][1]}</span>:
        state==='available'?<strong>发现新版本 {version}</strong>:updateLabels[state]}
    </div>
    {state==='available'&&!downloading&&<div className="update-links">
      {actions.map(action=>actionButton(action,packages[action][0]))}
    </div>}
    {error&&<p role="alert" className="warning">{error}</p>}
  </section>
}

function Menu({tools}) {
  const {session,setSession,rows,pinned,open,send,busy,disconnected,probe}=tools
  const choices=[
    ['records','原始明细与导出','查回包依据、筛选名称差异、导出 CSV'],
    ['import','导入回包','用本机文件匹配响应 ID'],
    ['probe','独立检测',busy==='probe'?'正在检测，请稍候…':probe?'查看上次检测结果':'新发测试请求，可能消耗额度，不能补录旧回包'],
  ]
  return <div className="tool-menu">
    <label>目标会话
      <select value={session?.key??''} disabled={!rows.length||!!busy} onChange={e=>setSession(rows.find(s=>s.key===e.target.value))}>
        {(!session||!rows.some(s=>s.key===session.key))&&<option value={session?.key??''}>{session?.name??(rows.length?'请选择会话':'暂无会话')}</option>}
        {rows.map(s=><option value={s.key} key={s.key}>{sessionLabel(s)}</option>)}
      </select>
    </label>
    {!rows.length&&<p>会话工具仅支持本机。可在实时监控中切换到「近 24 小时」查找本机会话。</p>}
    {!!rows.length&&!session&&<p>请先选择本机会话。远程会话不支持本机工具。</p>}
    {choices.map(([id,label,help])=>{
      const Icon=views[id][1]
      return <button className="tool-choice" key={id} aria-label={label}
        disabled={!!busy || (id!=='import'&&(!session||disconnected))} onClick={()=>open(id)}>
        <Icon/><span><strong>{label}</strong><small>{help}</small></span><ChevronRight/>
      </button>
    })}
    <button className="tool-choice pin-tool" aria-label="窗口置顶" disabled={!!busy}
      aria-pressed={pinned} onClick={()=>send('pin',{enabled:!pinned})}>
      <Pin/><span><strong>窗口置顶</strong></span><i aria-hidden="true"/>
    </button>
    <SoftwareUpdate tools={tools}/>
    {tools.feedback?.text&&<p role="status" className="good">{tools.feedback.text}</p>}
  </div>
}

function ImportView({tools:{send,session,busy,feedback,open}}) {
  return <>
    <p>选择 Responses API 回包或事件流文件，支持 JSON、JSONL、SSE 和 TXT。只提取响应 ID 与模型字段，不上传文件。</p>
    <div className="hint-box">只有相同 ID 才能匹配。导入仅本次打开有效，来源标为「导入」，不写入历史统计。请勿选择含登录信息的文件。</div>
    {feedback?.imported!=null&&<p className={feedback.imported?'good':'warning'} role="status">
      识别到 {feedback.imported} 个含模型名的响应 ID。{feedback.imported?'请在原始明细中核对匹配结果。':'请检查文件格式与模型字段。'}
    </p>}
    <div className="tool-actions">
      {!!feedback?.imported&&session&&<button className="secondary" onClick={()=>open('records')}>查看原始明细</button>}
      <button className="primary" disabled={!!busy} onClick={()=>send('import')}><FileInput/>{busy?'正在导入…':'选择回包文件'}</button>
    </div>
  </>
}

function ProbeView({tools:{session,busy,probe,clearProbe,open,send}}) {
  const valid=/^[A-Za-z0-9][A-Za-z0-9._:/+-]{0,199}$/.test(session.model??'')
  return <>
    <div className="probe-model"><span>{session.name}</span><strong>{session.model}</strong></div>
    {probe?.error?<p className="warning" role="alert">{probe.error}</p>:
      probe?<pre className="probe-result">{probe.text}</pre>:
      !valid?<p className="warning">无法识别这个会话的模型，请返回并重新选择会话。</p>:<>
      <p>将用 Codex 默认登录向 OpenAI 新发一条要求回复 OK 的请求，<strong className="warning">可能消耗额度</strong>。</p>
      <p>检测使用 HTTP 流式接口，不带原会话历史，不沿用自定义服务地址。Codex 可能附带全局指令、技能和环境信息。</p>
    </>}
    <div className="hint-box">结果只适用于这次独立请求，不会填入原会话或补录过去的回包。</div>
    <div className="tool-actions">
      <button className="secondary" disabled={!!busy} onClick={()=>open('tools')}>{probe?'完成':'取消'}</button>
      {probe?<button className="primary" onClick={clearProbe}>重新检测</button>:
      valid&&<button className="primary" disabled={!!busy}
        onClick={e=>{if(e.isTrusted)send('probe',{key:session.key,model:session.model,confirm:true})}}>
        <ScanSearch/>{busy?'正在检测…':'确认发送检测'}</button>}
    </div>
  </>
}

export function Toolbox({tools}) {
  const ref=useModal()
  const {view,open,feedback,busy}=tools
  const [title,Icon]=views[view]
  const back=!['capture','tools'].includes(view)
  useEffect(()=>{
    ref.current.scrollTop=0
    ref.current.querySelector('.tool-close').focus({preventScroll:true})
  },[view])
  return <dialog ref={ref} className={'toolbox '+(view==='records'?'expanded':'')}
    aria-labelledby="tool-title" onCancel={e=>{e.preventDefault();open(null)}}>
    <div className="tool-head">
      {back?<button aria-label="返回工具" title="返回工具" disabled={!!busy} onClick={()=>open('tools')}><ArrowLeft/></button>:<Icon/>}
      <h2 id="tool-title">{tools.linux&&view==='capture'?'核对模型名':title}</h2>
      <button aria-label="关闭" title="关闭" className="tool-close" onClick={()=>open(null)}><X/></button>
    </div>
    {view==='tools'&&<Menu tools={tools}/>}
    {view==='capture'&&<CaptureGuide tools={tools}/>}
    {view==='records'&&<RawRecords tools={tools}/>}
    {view==='import'&&<ImportView tools={tools}/>}
    {view==='probe'&&<ProbeView tools={tools}/>}
    {feedback?.error&&<p className="warning" role="alert">{feedback.error}</p>}
  </dialog>
}
