const planName=plan=>plan?plan[0].toUpperCase()+plan.slice(1):''
// Pacific midnight is 07:00 or 08:00 UTC on the same calendar date.
const pacificDay=start=>new Date(start*1000).toISOString().slice(5,10)

export function timeUntil(seconds) {
  if(seconds<=0) return '待更新'
  const minutes=Math.floor(seconds/60)
  if(!minutes) return '不到 1 分钟'
  const hours=Math.floor(minutes/60)
  if(hours>=24) return Math.floor(hours/24)+' 天'+(hours%24?' '+hours%24+' 小时':'')
  if(hours) return hours+' 小时'+(minutes%60?' '+minutes%60+' 分':'')
  return minutes+' 分钟'
}

export function eventLabel(event,format) {
  const prefix=event.plan?planName(event.plan)+' · ':''
  if(event.kind==='announcement') return prefix+'预告重置 · '+(event.deadline?'最迟 ':'预计 ')+format(event.target)
  if(event.kind==='notice' && event.dayStart){
    const first=format(event.dayStart).slice(0,5)
    const last=format(event.dayEnd-1).slice(0,5)
    const dates=first===last?first:first+' 至 '+last
    return prefix+'预告重置 · 推算为美西 '+pacificDay(event.dayStart)+'，本机 '+dates
  }
  return prefix+({
    signal:'出现重置执行信号，到账时间以账号回报为准',
    credit:'重置卡提醒，不计为自动重置',
    withdrawn:'计划可能推迟或取消',
    notice:'重置时间尚不明确'
  }[event.kind]??'暂无具体时间')
}

export function resetSummary(feed,plan,format) {
  const idle=(label,reason)=>({label,reason,announced:false})
  if(feed.state==='checking') return idle('正在检查预告','后台更新，不影响用量统计')
  if(feed.state==='offline') {
    if(feed.reason==='runtime') return idle('缺少连接组件','请重新安装完整版本')
    const reason={tls:'安全连接失败',service:'服务响应异常',data:'预测数据异常'}[feed.reason]
    return idle(reason||'预测同步中断','将自动重试，账号额度不受影响')
  }
  if(feed.state==='stale') return idle('预测已过期','超过 30 分钟未更新，等待新消息')
  const f=feed.forecast
  if(!f) return idle('暂无下一次预告',feed.events.length?'可展开查看近期重置记录':'暂时没有明确的重置时间')
  if(f.type==='pattern') return {
    label:format(f.time)+' 左右',badge:'低置信度',announced:false,
    reason:'近两次预告相隔 24 小时，尚无新预告'
  }
  if(f.plan && plan && f.plan!==plan) return idle('仅有 '+planName(f.plan)+' 预告','当前套餐暂无明确预告')
  if(f.type==='day') return {
    label:'已预告再次重置',badge:'时刻待定',announced:true,
    reason:'推算为美西 '+pacificDay(f.dayStart)
  }
  return {
    label:(f.deadline?'最迟 ':'预计 ')+format(f.time),badge:'提前预告',announced:true,
    reason:(f.plan?planName(f.plan)+' 套餐 · ':'')+'实际到账以账号回报为准'
  }
}

export function exampleResets(now) {
  const today=new Date(now*1000)
  today.setHours(8,0,0,0)
  const at=today.getTime()/1000
  return {state:'ok',checked:now,forecast:{type:'pattern',time:at+86400},events:[
    {kind:'signal',at:at+240},
    {kind:'announcement',at:at-81000,target:at,deadline:true},
    {kind:'announcement',at:at-168000,target:at-86400,deadline:true}
  ]}
}
