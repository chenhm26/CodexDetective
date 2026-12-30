import { findingText, problemNames } from './alerts.mjs'

const groups=[
  ['会话与连接',['compact','history','network']],
  ['资源占用',['disk','git','mcp','trees']],
  ['配置与保护',['config','rules','encoding','account','sandbox']]
]

export function accountAdvice({locked,failures,threshold}){
  if(locked)return '请等待系统解锁或联系管理员。'
  const count='密码验证已失败 '+failures+' 次'
  if(threshold>failures)return count+'，距锁定阈值还差 '+(threshold-failures)+' 次。'
  return count+(threshold>0?'，已达锁定阈值。':'。')
}

function accountSummary(account,watching){
  if(!watching)return '已关闭'
  if(!account)return '正在检查…'
  if(account.state==='unsupported')return '不支持此账户'
  if(account.state!=='local')return '状态未知'
  if(account.locked)return '账户已锁定'
  const limit=account.threshold>0?' / '+account.threshold:''
  if(account.failures===0)return '未锁定 · 0'+limit+' 次'
  return account.failures==null?'失败次数未知':'验证失败 '+account.failures+limit+' 次'
}

export function diagnosticRows(center){
  const {account,watching,windows,health,prefs,current}=center
  const {checks,config,disk}=health
  const compact=current.filter(item=>item.kind==='compact')
  const disabled=id=>prefs.disabled.includes(id)
  const off=disabled('diagnostic')&&!checks?.manual
  const diskPartial=disk?.rows?.some(row=>row.unavailable)
  const risks={account:watching&&!!account?.item,compact:compact.length>0,
    disk:!disabled('disk')&&!!disk?.rows?.some(row=>row.risk),
    config:config?.state==='invalid'&&!!config.settled}
  const missing={
    account:watching&&!!account&&(account.state!=='local'||(!account.locked&&account.failures==null)),
    config:!!config?.error||config?.state==='unavailable',
    disk:!disabled('disk')&&(!!disk?.error||!!diskPartial)
  }
  const configStatus={invalid:config?.settled?'格式异常':'等待写入完成',empty:'配置为空',missing:'未创建配置',unavailable:'暂时无法读取'}
  const summary={
    account:accountSummary(account,watching),
    compact:disabled('compact')?'提醒已关闭':compact.length?compact.length+' 个会话':'未见异常',
    disk:disabled('disk')?'按需检查':risks.disk?'持续增长':disk?.error?'检查失败':
      diskPartial?disk.rows.every(r=>r.unavailable)?'无法读取':'部分无法读取':
      disk?.rows?.length?'正在监测':'待采样',
    config:config?.error?'检查失败':configStatus[config?.state]??(config?.enabled?'备份已开启':'备份未开启')
  }
  const rows=[]
  for(const [group,ids] of groups){
    for(const id of ids){
      if(!windows&&['account','encoding','sandbox'].includes(id))continue
      const info=checks?.items?.[id]
      const sampled=!Object.hasOwn(summary,id)
      const risk=risks[id]??(!off&&!!info?.risk)
      const unavailable=!risk&&(missing[id]??(sampled&&!off&&!!(info?.unavailable||checks?.error||health.error)))
      const pending=(id==='account'&&watching&&!account)||(sampled&&!off&&!info&&!unavailable)
      const status=summary[id]??(off?'按需检查':findingText(id,info)??(unavailable?'检查失败':'待检查'))
      rows.push({id,name:problemNames[id],risk,unavailable,pending,status,
        group:risk?'需要关注':unavailable?'未能检查':group})
    }
  }
  return rows.sort((a,b)=>Number(b.risk)-Number(a.risk)||Number(b.unavailable)-Number(a.unavailable))
}

export function checkSummary(rows){
  const missing=rows.filter(row=>row.unavailable)
  return {risks:rows.filter(row=>row.risk).length,unavailable:missing.length,
    first:missing[0]?.id,pending:rows.some(row=>row.pending)}
}
