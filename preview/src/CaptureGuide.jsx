import { useEffect, useState } from 'react'
import { Button } from 'framework7-react'
import { Check, Radio, ShieldCheck, TriangleAlert } from 'lucide-react'

export function captureLabel({active,phase,desktop,disconnected,loading,linux}) {
  if(linux) return '核对模型名'
  if(active) return '采集已开启'
  if(!desktop || (disconnected||loading) && phase==='idle') return '回包采集指引'
  return ({checking:'检查启动入口',unavailable:'启动入口不可用',
    waiting:'等待退出',starting:'正在启动',connecting:'正在连接采集',
    timeout:'采集未连接',error:'采集启动失败'})[phase]??'核对模型名（可选）'
}

function Step({number,title,children}) {
  return <li><span>{number}</span><div><strong>{title}</strong><p>{children}</p></div></li>
}

function SSHSettingsLink({bridge}) {
  const [failed,setFailed]=useState(false)
  useEffect(()=>{
    function receive({data}) {
      if(data?.sshSettingsUnavailable) setFailed(true)
    }
    bridge.addEventListener?.('message',receive)
    return ()=>bridge.removeEventListener?.('message',receive)
  },[bridge])
  return <>
    {failed&&<p role="alert" className="warning">未能跳转。请按第一步手动打开 Codex 的 SSH 设置。</p>}
    <div className="tool-actions">
      <Button className="primary external" href="codex://settings/connections/ssh" target="_blank"
        rel="noreferrer" onClick={()=>setFailed(false)}>打开 Codex 的 SSH 设置</Button>
    </div>
  </>
}

export function RemoteSpeedGuide({help,bridge}) {
  return <>
    <p role="status"><strong>{help.label}</strong> · {help.message}</p>
    {help.setup&&<>
      <ol className="guide-steps">
        <Step number="1" title="选择或添加远程电脑">在 Codex 的「设置」→「连接」→「SSH」中，选择已有连接，或用「用户名@主机地址」添加连接。</Step>
        <Step number="2" title="开启自动连接">核对地址和端口，确认能用公钥登录。远程电脑需要 Python 3.9 或更高版本。</Step>
        <Step number="3" title="通过 SSH 打开同一个项目">侦探姬会自动匹配会话，读到最近 60 秒的输出后开始计速。</Step>
      </ol>
      {bridge&&bridge.platform!=='linux'&&<SSHSettingsLink bridge={bridge}/>}
    </>}
  </>
}

export function CaptureGuide({tools}) {
  const {active,phase,desktop,mac,disconnected,loading,send,open,busy}=tools
  if(tools.linux) return <div className="capture-guide">
    <p>Linux 版直接读取本机会话，无需重启 Codex。要核对某批请求的模型名，请导入含有相同响应 ID 的回包文件。</p>
    <div className="hint-box">导入结果仅在本次打开时有效。没有回包时，仍可查看速度和用量。</div>
    <div className="tool-actions">
      <button className="secondary" onClick={()=>open(null)}>关闭</button>
      <button className="primary" disabled={!!busy} onClick={()=>open('import')}>导入回包</button>
    </div>
  </div>
  const quit=mac?'切换到 Codex，按 ⌘Q 退出应用。只关窗口可能仍在后台运行。':'右键系统托盘里的 Codex 图标，选择「退出」。'
  const checking=phase==='checking'
  const waiting=phase==='waiting'
  const pending=checking||waiting||phase==='starting'||phase==='connecting'
  const unavailable=phase==='unavailable'
  const retry=unavailable||phase==='timeout'||phase==='error'
  const ready=desktop && !disconnected && !loading
  return <div className="capture-guide">
    {active ? <>
      <div className="guide-state success"><Check/>采集程序已连接</div>
      <p>继续正常使用 Codex。新一批输出完成后，在「请求明细」中查看回包模型及依据。无需额外发送测试请求。</p>
      <div className="hint-box">
        <strong>为什么还有「未采集」？</strong>
        <p>开启前的请求无法补录。新请求须匹配相同的响应 ID。若已收到响应但缺少模型字段，会显示「未返回模型」。</p>
      </div>
      {!mac&&<>
        <strong>「控制其他设备」列表为空？</strong>
        <p>如果上次用旧版侦探姬开启了采集，请等任务完成，从托盘退出 Codex，再用新版侦探姬开启采集。先保留原有配对。</p>
      </>}
      <strong>如何停用</strong>
      <p>等任务完成，{mac?'在 Codex 按 ⌘Q 退出，再从程序坞或「应用程序」打开。':'从系统托盘彻底退出 Codex，再从原来的快捷方式打开。'}单独关闭侦探姬不会停止已开启的采集。</p>
    </> : checking ? <>
      <div className="guide-state"><Radio/>{mac?'正在验证 Codex 应用':'正在检查 Windows 启动入口'}</div>
      <p>请先不要退出 Codex。检查通过后，侦探姬会提示你何时退出。如果 Codex 已退出，侦探姬会直接启动它。</p>
    </> : pending ? <>
      <div className="guide-state"><Radio/>{waiting?'等待你退出 Codex':phase==='starting'?'正在重开 Codex':'等待采集程序连接'}</div>
      {waiting ? <p>请先保存工作，等任务结束后，{mac?quit:'在 Windows 任务栏右下角展开托盘，右键 Codex 图标，选择「退出」。只关窗口可能仍在后台运行。'}</p> :
        <p>侦探姬会检查采集程序是否已连接。请不要重复打开 Codex，检测到连接后这里会自动更新。</p>}
      <div className="hint-box">请保持侦探姬运行，可以收起此面板。{waiting?'侦探姬不会强制结束进程。若改变主意，请点「取消等待」。':'若 45 秒后仍未连接，页面会提示重试。'}</div>
    </> : unavailable&&mac ? <>
      <div className="guide-state problem"><TriangleAlert/>无法验证 Codex 应用</div>
      <p>本次没有开启采集，无需退出 Codex。请确认已安装官方 Mac 桌面版，且应用内含命令行程序。</p>
      <p>仍可查看会话速度、用量和已有记录，或在「会话工具」中导入回包。</p>
    </> : unavailable ? <>
      <div className="guide-state problem"><TriangleAlert/>Codex 的 Windows 启动入口不可用</div>
      <p>为保留远程设备配对，这次没有开启采集。你可以继续使用当前的 Codex。若已退出，请从开始菜单打开 Codex。</p>
      <div className="hint-box">
        <strong>如何恢复采集</strong>
        <p>在 Windows 设置中搜索「应用执行别名」，检查 Codex 的入口是否启用。确认后回到这里重试。</p>
      </div>
    </> : <>
      <p>日常测速无需重启 Codex。需要核对模型名时，再开启回包采集。开启前的回包无法补录。</p>
      {retry&&<div className="guide-state problem"><TriangleAlert/>{phase==='timeout'?
        '尚未检测到采集程序。请检查 Codex 是否已完全退出，或桌面版更新后是否仍支持采集。':
        '无法启动。请检查 Codex 桌面版和侦探姬安装文件是否完整。'}</div>}
      <ol className="guide-steps">
        <Step number="1" title="保存工作，确认开启">等手上的任务结束，保留侦探姬窗口。{mac?'确认后先检查 Codex 应用签名和内置命令行程序。':desktop?'确认后先检查 Windows 启动入口，以保留原有的远程设备配对。':'请打开桌面版侦探姬，点顶栏铃铛右侧的采集按钮。'}</Step>
        <Step number="2" title="看到「等待退出」再退出 Codex">{quit}侦探姬会自动打开 Codex。如果已经退出，跳过这一步。</Step>
        <Step number="3" title="查看下一次回包">采集图标变蓝、斜线消失后，正常使用 Codex。在「请求明细」核对回包模型和依据。</Step>
      </ol>
      <div className="hint-box privacy"><ShieldCheck/><div>
        <strong>只在本机处理</strong>
        <p>诊断事件可能包含正文，仅在内存中筛选。采集文件只保存协议、模型名和响应 ID 摘要。普通方式重开 Codex 即可停用。</p>
      </div></div>
      {!desktop&&<p className="warning">网页仅展示教程。开启采集请使用 Mac 或 Windows 桌面版侦探姬。</p>}
      {desktop&&disconnected&&<p className="warning">本机连接中断，恢复后可确认采集状态。</p>}
      {desktop&&loading&&<p>正在读取本机的采集状态…</p>}
    </>}
    <div className="tool-actions">
      {(checking||waiting)&&!active&&<button className="secondary" disabled={!!busy} onClick={()=>send('capture.cancel')}>取消等待</button>}
      <button className={active||pending||!ready?'primary':'secondary'} onClick={()=>open(null)}>
        {pending&&!active?'收起':active||!ready?'知道了':'暂不开启'}
      </button>
      {ready&&!active&&!pending&&<button className="primary" disabled={!!busy}
        onClick={e=>{if(e.isTrusted) send('capture.start',{confirm:true})}}>
        <Radio/>{retry?'确认重试':'确认开启采集'}
      </button>}
    </div>
  </div>
}
