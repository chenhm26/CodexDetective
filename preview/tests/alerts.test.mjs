import test from 'node:test'
import assert from 'node:assert/strict'
import { healthAlerts, storageSize, accountStep, alertStep, defaults, notification, quotaLow, alertGroups, alertDigest, miniNotice, bannerEnabled, filterAlerts } from '../src/alerts.mjs'

const row={key:'a',name:'示例',finished:false,at:600,startedAt:500}
const view=(time,s=row,opts={})=>({time,allRows:[s],...opts})
const init=alertStep(null,view(900),defaults)
const step=(prev,data,prefs=defaults)=>alertStep(prev,data,prefs)
const kinds=state=>state.events.map(e=>e.kind)
const complete={...row,finished:true,endedAt:901,outcome:'complete'}

test('本机风险按问题定位，静音和停止检查都不发系统通知',()=>{
  const sample={checks:{items:{git:{risk:true,summary:'空闲仍繁忙'},network:{risk:false}}}}
  const items=healthAlerts(sample,defaults)
  assert.equal(items[0].topic,'git')
  assert.match(items[0].detail,/后台资源占用/)
  assert.equal(notification(items,{...defaults,system:true,muteUntil:100},90),null)
  assert.equal(miniNotice(items,true).kind,'diagnostic')
  assert.deepEqual(healthAlerts(sample,{...defaults,disabled:['diagnostic']}),[])
})

test('进程多只提醒来源未确定，避免让用户误停某个工具',()=>{
  const checks={items:{mcp:{risk:true,summary:'26 个 Node 进程'}}}
  const [warning]=healthAlerts({checks},defaults)
  assert.equal(warning.topic,'mcp')
  assert.match(warning.detail,/进程较多.*来源待确认/)
  assert.doesNotMatch(warning.detail,/MCP|Node|停用/)
})

const newWeek=(time,at,patch={})=>view(time,row,{meters:[
  {minutes:300,at:time,used:78},
  {plan:'pro',minutes:10080,at:time,used:7,identified:true,weekConfirmedAt:at,...patch}
]})
test('正常到期后的空档和提前重置都等周回报，未触及低额度线也可庆祝',()=>{
  const waiting=step(init,view(901,row,{resets:{forecast:null,restoredAt:901}}))
  assert.ok(!waiting.weekReset)
  const first=step(waiting,newWeek(904,902))
  assert.equal(first.weekReset,902)
  assert.deepEqual(first.events,[])
  const poll=step(first,newWeek(905,902))
  assert.ok(!poll.weekReset)
  const gap=step(poll,view(906))
  assert.ok(!step(gap,newWeek(907,902)).weekReset)
  assert.equal(step(gap,newWeek(907,907)).weekReset,907)
})
test('启动、离线重连、历史补读、未知账号和非周窗口均不补播',()=>{
  const first=step(null,newWeek(902,902))
  const retry=step(init,{...view(901),failed:true})
  for(const state of [first,step(first,newWeek(903,902)),step(retry,newWeek(905,904)),
    step(init,newWeek(960,960)),step(init,newWeek(902,895)),step(init,newWeek(902,903)),
    step(init,newWeek(902,902,{identified:false})),step(init,newWeek(902,902,{minutes:300})),
    step(init,newWeek(902,902,{minutes:43200}))])assert.ok(!state.weekReset)
})
test('停用额度恢复时消耗这次重置，重新打开或改阈值不会重播',()=>{
  const data=newWeek(902,901)
  const off=step(init,data,{...defaults,disabled:['restored']})
  assert.ok(!off.weekReset)
  assert.ok(!step(off,data).weekReset)
})
test('同时恢复短窗和周额度时只替换周横幅，保留两项未读',()=>{
  const low=newWeek(900,850)
  for(const m of low.meters)m.used=98
  const next=step(step(null,low),newWeek(901,901))
  assert.deepEqual(kinds(next),['restored','restored'])
  assert.deepEqual(next.recent.map(e=>!!e.weekReset),[false,true])
})

const local=(failures,threshold=10,locked=false)=>({state:'local',failures,threshold,locked})
test('会话断开后两种小窗仍可提示独立的本机风险，隐藏过时的任务提醒',()=>{
  const task={kind:'done',detail:'任务'}
  const {item}=accountStep(null,local(3))
  assert.equal(miniNotice([task],true),null)
  assert.deepEqual(miniNotice([task,item],true),alertDigest([item]))
  assert.equal(miniNotice([task,item],false).kind,'many')
  assert.equal(miniNotice([],false),null)
})
test('本机首次已有风险就提醒，次数更新不中断，接近阈值和实际锁定各提醒一次',()=>{
  let account
  const advance=(...args)=>account=accountStep(account,local(...args))
  assert.equal(advance(7).notify,true)
  assert.match(account.item.detail,/7.*10/)
  assert.equal(advance(7).notify,false)
  assert.equal(advance(8).notify,true)
  assert.equal(advance(9).notify,false)
  assert.match(account.item.detail,/9.*10/)
  assert.equal(advance(10).locked,false)
  assert.equal(advance(0,10,true).notify,true)
  assert.match(account.item.detail,/已锁定/)
  assert.equal(advance(0,10,true).notify,false)
  assert.equal(advance(7).notify,false)
  assert.equal(advance(8).notify,true)
  assert.equal(advance(10,10,true).notify,true)
  assert.equal(advance(0).item,null)
  assert.equal(advance(1).notify,true)
})

test('未知计数、未知阈值、没有锁定策略和读取中断均不猜测风险次数',()=>{
  assert.equal(accountStep(null,local(null)).item,null)
  assert.equal(accountStep(null,{state:'unsupported'}).item,null)
  for(const threshold of [null,0]){
    const value=accountStep(null,local(5,threshold))
    assert.equal(value.notify,true)
    assert.doesNotMatch(value.item.detail,/10|接近|已锁定/)
    const lost=accountStep(value,{state:'unknown'})
    assert.match(lost.item.detail,/无法确认/)
    assert.equal(accountStep(lost,local(5,threshold)).notify,false)
  }
  assert.equal(accountStep(null,local(2,4)).level,2)
  assert.equal(accountStep(null,local(2,20)).level,1)
})

test('浏览器线索只留在窗口中，系统通知遵守静音和关闭选择',()=>{
  const risk=accountStep(null,{...local(3),browser:'Chrome'})
  assert.match(risk.item.detail,/Chrome/)
  assert.match(accountStep(null,local(7,10)).item.detail,/还差 3 次/)
  const events=[risk.item]
  assert.equal(filterAlerts(events,'Windows',false,[]).length,1)
  assert.equal(notification(events,defaults,1),null)
  const prefs={...defaults,system:true}
  assert.equal(notification(events,prefs,1),'account')
  assert.equal(notification(events,{...prefs,disabled:['account']},1),null)
  assert.equal(notification(events,{...prefs,muteUntil:10},1),null)
})

test('同轮频繁压缩只弹出一次，未知来源不推断为自动，切换任务重新计数',()=>{
  const compressed={...row,compaction:{count:3,at:901,auto:false}}
  const a=step(init,view(901,compressed))
  assert.deepEqual(kinds(a),['compact'])
  assert.match(a.current[0].detail,/3 次/)
  assert.doesNotMatch(a.current[0].detail,/自动|死循环/)
  const b=step(a,view(903,row))
  assert.deepEqual(kinds(step(b,view(905,compressed))),[])
  const next={...compressed,startedAt:904,compaction:{count:4,at:905,auto:true}}
  const c=step(a,view(905,next))
  assert.deepEqual(kinds(c),['compact'])
  assert.match(c.current[0].detail,/自动/)
  assert.deepEqual(kinds(step(init,view(901,compressed),{...defaults,disabled:['compact']})),[])
  assert.deepEqual(kinds(step(init,view(901,{...compressed,finished:true}))),[])
})

test('提醒按项目、设备、类别和收藏组合过滤，保持消息原有顺序',()=>{
  const data=[{kind:'done',session:{key:'a',name:'同步',project:'网店'},detail:'同步'},
    {kind:'done',session:{key:'b',name:'同步',device:'Tablet',project:'门店'},detail:'同步'},
    {kind:'low',detail:'周余 6%'}]
  const search=(query,pinned=false)=>filterAlerts(data,query,pinned,['b'])
  assert.deepEqual(search('网店'),[data[0]])
  assert.deepEqual(search(' TaBlet '),[data[1]])
  assert.deepEqual(search('门店  tablet 完成'),[data[1]])
  assert.deepEqual(search('完成'),data.slice(0,2))
  assert.deepEqual(search('同步',true),[data[1]])
  assert.deepEqual(search('额度',true),[])
  assert.deepEqual(search('6%'),[data[2]])
  assert.deepEqual(search(''),data)
})

test('单条窗口横幅标明项目，系统通知只传类型',()=>{
  const events=step(init,view(901,{...complete,project:'网店'})).events
  assert.match(alertDigest(events).detail,/网店.*示例/)
  assert.equal(notification(events,{...defaults,system:true},901),'done')
})

test('同类提醒集中展示，最长等待排在前面，不改动原始顺序',()=>{
  const allRows=[310,430,880,490].map((wait,i)=>({...row,at:900-wait,key:String(i)}))
  const current=step(null,{allRows,time:900},defaults).current
  const [{items}]=alertGroups(current)
  assert.deepEqual(items.map(e=>e.session.key),['2','3','1','0'])
  assert.equal(current[0].session.key,'0')
  assert.match(alertDigest(items).title,/4/)
  assert.match(alertDigest(items).detail,/14 分钟/)
  assert.equal(alertDigest([items[0]]).detail,items[0].detail)
})

test('合并提示区分类型，静音、关闭横幅均不影响记录',()=>{
  const batch=[{kind:'done',detail:'甲'},{kind:'done',detail:'乙'},{kind:'low',detail:'周余 3%'}]
  assert.deepEqual(alertDigest(batch),{kind:'many',title:'3 条新提醒',detail:'任务完成 2 条 · 额度偏低 1 条'})
  assert.equal(bannerEnabled(defaults,40),true)
  assert.equal(bannerEnabled({...defaults,banner:false},40),false)
  assert.equal(bannerEnabled({...defaults,muteUntil:50},40),false)
  assert.equal(bannerEnabled({...defaults,muteUntil:50},50),true)
  assert.equal(step(init,view(901,complete),{...defaults,banner:false}).recent.length,1)
})

test('余量提醒线使用偏好，过期、未来与停用状态不触发',()=>{
  const prefs={...defaults,low:20}
  const meter={plan:'pro',minutes:10080,at:900,used:86}
  const low=m=>quotaLow(m,900,prefs)
  assert.equal(low(meter),true)
  assert.equal(low({...meter,used:80}),true)
  assert.equal(low({...meter,used:79.99}),false)
  assert.equal(quotaLow(meter,900,defaults),false)
  assert.equal(quotaLow(meter,900,{...prefs,disabled:['low']}),false)
  for(const patch of [{at:901},{at:-1},{expired:true},{used:null}]){
    const m={...meter,...patch}
    assert.equal(low(m),false)
    assert.equal(step(null,view(900,complete,{meter:m}),prefs).current.length,0)
  }
  assert.equal(step(null,view(900,complete,{meter}),prefs).current[0].kind,'low')
})

test('completion requires an observed transition and is independent of filters',()=>{
  assert.deepEqual(kinds(step(null,view(901,complete))),[])
  const state=step(init,view(901,complete,{rows:[]}))
  assert.deepEqual(kinds(state),['done'])
  assert.deepEqual(kinds(step(state,view(902,complete))),[])
  for(const patch of [{outcome:'aborted'},{endedAt:400},{startedAt:901}])
    assert.deepEqual(kinds(step(init,view(901,{...complete,...patch}))),[])
  const offline=step(init,{failed:true})
  assert.deepEqual(kinds(step(offline,view(902,complete))),[])
})
test('long silence excludes tools, approvals, missing remote data and paused connection',()=>{
  assert.deepEqual(init.current.map(e=>e.kind),['stall'])
  assert.deepEqual(kinds(init),[])
  for(const patch of [{activity:'tool'},{activity:'approval'},{origin:'remote-control',minute_tokens:null}])
    assert.equal(step(null,view(901,{...row,...patch})).current.length,0)
  assert.equal(step(init,{failed:true}).current.length,0)
})
test('all outstanding conditions visible but only novel crossings produce a notification',()=>{
  const data=view(901,{...row,status:'名称不同'},{
    alerts:[{model:'abc',effort:'high',length:'1024+'}],meter:{plan:'pro',at:901,used:96,minutes:300}})
  const next=step(init,data)
  assert.deepEqual(next.current.map(e=>e.kind).sort(),['diff','low','slow','stall'])
  assert.equal(notification(next.events,defaults,901),null)
  assert.equal(notification(next.events,{...defaults,system:true,muteUntil:902},901),null)
  assert.equal(notification(next.events,{...defaults,system:true},901),'many')
  assert.deepEqual(kinds(step(next,data)),[])
})
test('recovery requires a newer, fresh report on the same account and window',()=>{
  const meter={plan:'pro',at:896,used:96,minutes:300}
  const low=step(null,view(900,row,{meters:[meter]}))
  const change=patch=>step(low,view(902,row,{meters:[{...meter,used:2,at:901,...patch}]}))
  assert.deepEqual(kinds(change({})),['restored'])
  const waiting=step(low,view(901,row,{meters:[]}))
  assert.deepEqual(kinds(step(waiting,view(902,row,{meters:[{...meter,used:2,at:902}]}))),['restored'])
  for(const patch of [{at:895},{identified:false},{minutes:10080},{since:901},{plan:'other'}])
    assert.deepEqual(kinds(change(patch)),[])
  assert.equal(step(null,view(2000,complete,{meter})).current.length,0)
})

test('开启本机诊断后，无备份时也能提醒语法错误，等待文件稳定并尊重关闭设置',()=>{
  const config={state:'invalid',message:'语法错误',enabled:false,settled:true}
  const checks={at:123,items:{}}
  assert.equal(healthAlerts({config,checks},defaults)[0]?.kind,'config')
  assert.deepEqual(healthAlerts({config:{...config,settled:false},checks},defaults),[])
  assert.deepEqual(healthAlerts({config,checks},{...defaults,disabled:['diagnostic']}),[])
})

test('磁盘预警和配置风险不依赖会话列表，不抢在写入完成前报错',()=>{
  const disk={rows:[{key:'logs',label:'日志',risk:true,growth:310*2**20,free:300*2**20},
    {key:'trace',label:'跟踪',risk:false}]}
  const config={state:'invalid',message:'文件损坏',enabled:true,settled:true}
  const current=healthAlerts({disk,config},defaults)
  assert.equal(healthAlerts({config:{enabled:true,state:'unavailable',message:'文件超限'}},defaults)[0]?.detail,'文件超限')
  assert.deepEqual(current.map(a=>a.kind),['disk','config'])
  assert.match(current[0].detail,/310 MiB.*300 MiB/)
  assert.equal(miniNotice(current,true).kind,'many')
  assert.deepEqual(healthAlerts({disk,config},{...defaults,disabled:['disk','config']}),[])
  for(const detail of [{settled:false},{state:'empty'},{enabled:false}]){
    assert.deepEqual(healthAlerts({config:{...config,...detail}},defaults),[])
  }
  assert.equal(storageSize(null),'—')
  assert.equal(storageSize(0),'0 B')
  assert.equal(storageSize(-1024),'-1 KiB')
})

test('仅收藏任务弹出时按收藏键筛选，未收藏任务仍保留未读记录',()=>{
  const prefs={...defaults,pinnedOnly:true,pins:['b'],system:true}
  const first=step(null,{time:900,allRows:[row,{...row,key:'b'}]},prefs)
  const next=step(first,{time:901,allRows:[complete,{...complete,key:'b',origin:'remote-control'}]},prefs)
  assert.deepEqual(kinds(next),['done','done'])
  assert.equal(next.recent.length,2)
  assert.equal(notification(next.events,prefs,901),'done')
  assert.equal(notification(next.events,{...prefs,pins:[]},901),null)
  assert.equal(notification(next.events,{...prefs,pinnedOnly:false},901),'many')
  assert.equal(notification(next.events,{...prefs,disabled:['done']},901),null)
  assert.equal(notification(next.events,{...prefs,muteUntil:902},901),null)
})

test('收藏限制不隐藏额度、速度和本机风险，不把未收藏任务计入合并通知',()=>{
  const prefs={...defaults,pinnedOnly:true,pins:['b'],system:true}
  for(const kind of ['low','restored','slow','account','disk','config']){
    const events=[{kind,session:null},{kind:'compact',session:{key:'a'}}]
    assert.equal(notification(events,prefs,600),kind)
    assert.equal(notification(events,{...prefs,disabled:[kind]},600),null)
    assert.equal(notification(events,{...prefs,pins:['a']},600),'many')
  }
})
