import {demoPrice} from './quota.mjs'

export const modelIssue = status => status === '名称不同' || status === '回报有差异'
export const recentRates = session => (session?.recent ?? []).map(s=>s.batch).filter(Number.isFinite)
// Only explicit current live rows may contribute remote counts. Ignore legacy snapshots.
export const isRemote = row => row?.origin==='remote-control'
const visible = row => isRemote(row)||(!row.device&&!row.catalogOnly)
const measurable = row => isRemote(row)?Number.isSafeInteger(row.minute_tokens)&&row.minute_tokens>=0:
  Number.isFinite(row.minute_tokens)||Number.isFinite(row.rate)
export const pickRows = (rows, range) => rows.filter(s=>visible(s)&&(range!=='active'||!s.finished))
export const sessionLabel = s => isRemote(s)?s.device+' · '+s.name:s?.name

export function peakModelText(model,compact=false) {
  if(!model)return '未记录模型'
  const {name,source}=model
  if(source==='conflict')return '回包模型有冲突'
  if(source==='mixed'||source==='partial'){
    const label=source==='mixed'?'多模型':'部分模型未知'
    return compact||!name?label:label+' · '+name
  }
  if(!name)return '模型未知'
  if(source==='reported')return compact?name:name+'（回包）'
  if(source==='requested')return name+'（请求）'
  if(source==='selected')return name+'（选用）'
  return '模型未知'
}

const sshStates = {
  local:'仅读本机', connecting:'连接中', online:'已连接', catchingUp:'正在补读', partial:'部分可读',
  empty:'暂无可读记录', offline:'暂时离线', untrusted:'未通过验证', unsupported:'采集器不可用',
  storage:'缓存不可写', unavailable:'连接信息不可读', starting:'检查中', missing:'远程日志缺失',
  outside:'远程日志路径不匹配', unreadable:'远程日志不可读', invalid:'部分记录无法解析'
}

const speedAdvice = {
  local:'本机能看到这条会话，但近 60 秒没收到输出计数。可通过 SSH 读取远程用量。',
  online:'最近 60 秒没有收到输出计数。下次收到时会自动计速，无需重新连接。',
  connecting:'正在连接远程电脑。连接成功并读到最近 60 秒的输出后，会自动计速。',
  catchingUp:'正在补读远程记录。读到最近 60 秒的输出后，会自动计速。',
  offline:'请确认远程电脑已开机、网络可用，并在 Codex 中检查现有 SSH 连接的地址和端口。',
  untrusted:'请在 Codex 中检查主机身份和公钥登录。确认主机密钥无误后再连接。',
  unsupported:'请检查远程电脑能否运行 Python 3.9 或更高版本，以及当前用户能否读取 Codex 日志。',
  storage:'请检查本机的剩余空间和同步目录的写入权限。',
  unavailable:'暂时读不到 Codex 的连接信息。侦探姬会自动重试。',
  starting:'正在检查 Codex 的连接信息，请稍候。',
  partial:'部分记录无法读取。请检查远程电脑上的会话日志和读取权限。',
  empty:'尚未读到远程记录。请确认 SSH 登录的用户与运行 Codex 的用户一致。',
  missing:'找不到这条会话的日志。请确认远程电脑上仍保留该会话的记录。',
  outside:'会话日志不在可读取的目录中。请检查远程电脑上的 Codex 数据目录。',
  unreadable:'请确认 SSH 登录的用户有权读取这条会话的日志。',
  invalid:'有些用量记录无法解析。读到新的有效输出后，会自动计速。',
}

export function remoteSpeedHelp(row,ssh,stale=false) {
  if(stale||!ssh||!isRemote(row)||row.finished||row.unavailable||row.minute_tokens!=null) return null
  // A failed catalog check can temporarily mark every thread as local.
  const state=ssh.state==='ready'?row.sshState:ssh.state
  if(!Object.hasOwn(speedAdvice,state)||(state==='local'&&!(ssh.known>0))) return null
  const setup=state==='local'
  return {setup,label:setup?'未匹配 SSH':sshStates[state],message:speedAdvice[state]}
}

export function sshLabel(ssh) {
  if (!ssh) return ''
  if (ssh.state!=='ready') return '远程采集 · '+sshStates[ssh.state]
  if (!ssh.known) return ''
  if (!ssh.enabled) return '远程 · 仅读本机'
  const detail = [...new Set(ssh.states)].filter(s=>s!=='online').map(s=>sshStates[s])
  return ['远程已连接 '+ssh.online+'/'+ssh.known+' 台',...detail].join(' · ')
}

export function sshHint(ssh) {
  const issues = Object.entries(ssh.issues??{}).map(([reason,n])=>sshStates[reason]+' '+n+' 个会话')
  const summary = '已连接台数 / 已识别的配对电脑。自动使用 Codex 已启用且可验证的 SSH 连接，其他电脑仅读本机已有计数。'
  const cache=ssh.fallback?' 应用目录不可用，已改用当前用户缓存。':''
  return summary+cache+(issues.length?' 近 15 天内，'+issues.join('，')+'。已读取的输出仍参与计速。':'')
}

export function remoteTime(row) {
  return row.activityAt?'任务活动 '+clock(row.activityAt):'目录更新于 '+clock(row.catalogAt)
}

export function remoteHint(row,helpLabel) {
  if (!isRemote(row)) return ''
  const source = sshStates[row.sshState] || sshStates.local
  const timing = row.counterSource==='token_count'?'按用量通知的记录时间计速，通知可能晚于实际输出。':'按近 60 秒实测输出计速。'
  if(row.minute_tokens!=null) return source+' · '+timing
  const reason=helpLabel||(row.sshState==='local'?'未匹配可用的 SSH 采集连接，仅读本机记录':source)
  return reason+' · 近 60 秒暂无输出计数，未计入合计。'+remoteTime(row)
}

export function speedSummary(rows, range) {
  const measured = pickRows(rows,range).filter(measurable)
  return {total:totalRate(measured),count:measured.length}
}

export function totalRate(rows) {
  rows = rows.filter(s=>visible(s)&&(!isRemote(s)||measurable(s)))
  if (!rows.length) return null
  // Keep a lone session identical to its row even on a Python/JS rounding tie.
  if (rows.length===1 && Number.isFinite(rows[0].rate)) return rows[0].rate
  let tokens = 0
  for (const row of rows) {
    // Older snapshots only have the rounded per-session speed.
    if (Number.isFinite(row.minute_tokens)) tokens += row.minute_tokens
    else if (Number.isFinite(row.rate)) tokens += row.rate * 60
    else return null
  }
  return tokens / 60
}

export function labelState(s, now, stale=false) {
  if (stale) return '等待重连'
  if (s.outcome==='aborted') return '已中止'
  if (s.outcome==='complete') return '已完成'
  if (s.finished) return '已结束'
  if (isRemote(s)&&!measurable(s)) return '未计速'
  if (s.activity==='approval') return '待确认'
  if (s.activity==='tool') return '工具中'
  if (s.at == null) return '待回报'
  return now - s.at < 60 ? '有更新' : '暂无更新'
}

export function elapsed(seconds) {
  const n=Math.max(0,Math.floor(seconds))
  if(n<60) return n+' 秒'
  if(n<3600) return Math.floor(n/60)+' 分钟'
  return Math.floor(n/3600)+' 小时'
}

export function outputAt(s) {
  return (s.lastOutput===undefined?s.at:s.lastOutput)??s.startedAt
}

export function taskDetail(s,now,stale=false) {
  if(s.unavailable) return '已离开监控范围'
  const label=labelState(s,now,stale)
  if(stale||s.finished||!measurable(s)&&isRemote(s)) return label
  if(s.activity==='approval') return '正在等待确认'
  if(s.activity==='tool') return '正在执行工具'
  const at=outputAt(s)
  if(at==null) return '等待首次回报'
  const ago=elapsed(now-at)
  if(s.at==null || s.lastOutput===null) return '已等 '+ago+' · 暂无输出'
  return now-at>=60 ? ago+'无新输出' : ago+'前有输出'
}

export function matchesSearch(query) {
  const terms=query.toLowerCase().match(/\S+/g)
  if(!terms) return ()=>true
  return (...fields)=>{
    const text=fields.join('\n').toLowerCase()
    return terms.every(term=>text.includes(term))
  }
}

export function findSessions(rows,query,pins,onlyPins,device='') {
  if(!query.trim()&&!onlyPins&&!device&&!pins.length) return rows
  const matches=matchesSearch(query)
  const favorites=new Set(pins)
  const visible=rows.filter(s=>{
    if(onlyPins&&!favorites.has(s.key)) return false
    const remote=isRemote(s)
    if(device==='local'&&remote || device==='remote'&&!remote) return false
    if(device&&device!=='local'&&device!=='remote'&&(!remote||s.device!==device)) return false
    const state=s.finished||s.activity||remote&&!measurable(s)?labelState(s,s.at):''
    return matches(s.name,s.project,s.device,remote?'远程':'本机',s.model,s.requested,s.reported,state)
  })
  if(!favorites.size||onlyPins) return visible
  return visible.sort((a,b)=>Number(favorites.has(b.key))-Number(favorites.has(a.key)))
}

// Following a task is independent of membership in the "active" list.
export function taskIdentity(row){
  if(!row) return null
  const {key,name,device,origin,project}=row
  return {key,name,device,origin,project}
}

export function displayedTask(rows,allRows,selected,watch){
  if(watch) return allRows?.find(s=>s.key===watch.key)??{...watch,unavailable:true}
  return rows.find(s=>s.key===selected?.key)??rows[0]??null
}

export function emptyResults({onlyPins,query,device},pins,range){
  if(onlyPins&&!pins.length) return {text:'还没有收藏。点会话左侧的星标即可收藏。',expand:false}
  const what=onlyPins?'收藏的会话':'会话'
  const text=query.trim()?'未找到匹配「'+query.trim()+'」的'+what:
    device?'所选设备在此范围内没有'+what:
    range==='active'?'当前没有进行中的收藏任务':'这段时间没有找到收藏的会话'
  return {text,expand:range!=='24'}
}

export function splitName(name) {
  const chars=Array.from(name)
  if(chars.length<=10) return [name,'']
  const ending=name.split(' · ').at(-1)
  const size=ending&&ending!==name&&ending.length<=12?Array.from(ending).length:5
  return [chars.slice(0,-size).join(''),chars.slice(-size).join('')]
}

export function refreshTable(incoming, previous, key) {
  const order = new Map(previous.map((s,i)=>[s.key,i]))
  const index = s => order.get(s.key) ?? previous.length
  const rows = incoming.slice().sort((a,b)=>index(a)-index(b) ||
    Number(a.finished)-Number(b.finished) || b.rate-a.rate)
  const selected = rows.find(s=>s.key===key) || rows.find(s=>!s.finished&&measurable(s)) ||
    rows.find(s=>!s.finished) || rows[0] || null
  return {rows, selected}
}

export const formatSpeed = n => Number.isFinite(n) ? n.toFixed(1) : '—'
const numbers=new Intl.NumberFormat('zh-CN')
const times=new Intl.DateTimeFormat('zh-CN',{hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false})
export const count = n => n==null ? '—' : numbers.format(n)
export const clock = t => t==null ? '—' : times.format(t*1000)

// Only file previews and the design sandbox use these fixed, non-personal examples.
export function demoData(range,showRemote=false) {
  const time = new Date(2026,11,21,11,1,52).getTime()/1000
  const sample = [
    ['开发 v0.14',57.5,48.3,32741,6,'桌面工具'],
    ['更新 GitHub 发布说明',26.6,40.8,2962,15,'桌面工具'],
    ['分析请求日志',157.8,166.7,14608,1,'日志中心'],
    ['批量生成测试数据',281.2,302.3,21162,8,'测试平台'],
    ['整理历史统计',0,28.6,1268,380,'日志中心'],
    ['检查版本兼容性',0,19.2,3220,3850],
  ]
  const rows = sample.filter(a=>a[4] < (range==='24'?86400:3600)).map(([name,rate,batch,total,age,project],i)=>{
    const requested='gpt-6.3-astra'
    const recent = Array.from({length:22},(_,n)=>({
      at:time-age-(21-n)*7, inputs:48600, cached:43700, writes:0, usd:demoPrice(Math.round(3*batch)), requested, reported:requested, source:'示例', status:'同名',
      tokens:Math.round(3*batch), batch:n===21 ? batch : batch*(0.4+0.027*n+Math.sin(n*1.3+i)*0.13),
    }))
    return {...recent.at(-1), turn_usd:Number(recent.reduce((sum,c)=>sum+c.usd,0).toFixed(9)),
      name, project, model:requested, rate, minute_tokens:Math.round(rate*60), total, key:'sample-'+i,
      finished:age>60, recent}
  })
  if(showRemote) {
    const remote=rows[2]
    Object.assign(remote,{origin:'remote-control',device:'远程 A',catalogAt:remote.at,
      reported:'未采集',status:'未采集',source:''})
    remote.recent=remote.recent.map(r=>({...r,status:'未采集',reported:'未采集',source:''}))
    rows.push({origin:'remote-control',device:'远程 B',name:'整理单元测试',key:'remote-sample',
      catalogAt:time-207,minute_tokens:null,rate:null,recent:[],finished:null,at:null,
      model:'—',requested:'—',reported:'—',status:'无计数'})
  }
  return {rows,time,skipped:0,capturing:false}
}
