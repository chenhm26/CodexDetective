import test from 'node:test'
import assert from 'node:assert/strict'
import { accountStep, alertStep, defaults, notification, quotaLow, alertGroups, alertDigest, miniNotice, bannerEnabled, filterAlerts } from '../src/alerts.mjs'

const row={key:'a',name:'示例',finished:false,at:600,startedAt:500}
const view=(time,s=row,opts={})=>({time,allRows:[s],...opts})
const init=alertStep(null,view(900),defaults)
const step=(prev,data,prefs=defaults)=>alertStep(prev,data,prefs)
const kinds=state=>state.events.map(e=>e.kind)
const complete={...row,finished:true,endedAt:901,outcome:'complete'}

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
  const events=[risk.item]
  assert.equal(filterAlerts(events,'Windows',false,[]).length,1)
  assert.equal(notification(events,defaults,1),null)
  const prefs={...defaults,system:true}
  assert.equal(notification(events,prefs,1),'account')
  assert.equal(notification(events,{...prefs,disabled:['account']},1),null)
  assert.equal(notification(events,{...prefs,muteUntil:10},1),null)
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
