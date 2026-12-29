import test from 'node:test'
import assert from 'node:assert/strict'
import { findSessions, taskDetail } from '../src/sessions.mjs'

test('按项目、设备和标题搜索，收藏优先且不打乱同组相对位置',()=>{
  const rows=[{key:'a',name:'保留',project:'Paint'}, {key:'b',name:'Paint 设计'},
    {key:'c',name:'测试',device:'Paint PC'}, {key:'d',name:'无关'}]
  assert.deepEqual(findSessions(rows,' paint ',['c'],false).map(r=>r.key),['c','a','b'])
  assert.deepEqual(findSessions(rows,'',['c'],true),[rows[2]])
  assert.equal(rows[0].key,'a')
})

test('没有证据时只陈述上次输出，不误判卡死或已完成',()=>{
  assert.match(taskDetail({...one,at:4},125),/2 分.*无新输出/)
  assert.match(taskDetail({...one,at:4,activity:'tool'},90),/工具/)
  assert.match(taskDetail({...one,at:4,activity:'approval'},90),/确认/)
  assert.match(taskDetail({...done,outcome:'aborted'},90),/中止/)
  assert.match(taskDetail(unknown,90),/未计速/)
  assert.match(taskDetail(one,90,true),/重连/)
})
import { pickRows, refreshTable, labelState, recentRates, modelIssue, totalRate, formatSpeed, speedSummary, sshLabel, sshHint, remoteHint } from '../src/sessions.mjs'

const one = {key:'a', rate:22, at:3, finished:false, recent:[{batch:0},{batch:null},{batch:8}]}
const two = {key:'b', rate:31, at:22, finished:false}
const done = {key:'c', rate:99, at:27, finished:true}
const directory = {key:'d', device:'远程 A', catalogOnly:true, rate:null, minute_tokens:null, finished:null, at:null}

const remote={key:'r',device:'远程 1234',origin:'remote-control',rate:92,minute_tokens:5520,finished:false,at:20}
const unknown={...remote,key:'u',rate:null,minute_tokens:null,finished:null,at:null}

test('目录落后时显示远程任务活动，缺少用量时解释未计速原因',()=>{
  const row={...unknown,activityAt:100,catalogAt:1,sshState:'local'}
  assert.match(remoteHint(row),/未匹配.*SSH.*任务活动/)
  assert.doesNotMatch(remoteHint(row),/目录更新/)
  assert.match(sshHint({fallback:true}),/用户缓存/)
})

test('远程连接状态独立于近一分钟的输出，部分可读也保留实测',()=>{
  const status = {online:1,enabled:1,known:4,state:'ready',states:['partial']}
  assert.equal(sshLabel(status),'远程已连接 1/4 台 · 部分可读')
  assert.match(sshHint({...status,issues:{missing:14}}),/远程日志缺失 14 个会话/)
  assert.match(sshLabel({...status,online:0,states:['untrusted']}),/未通过验证/)
  assert.match(remoteHint({...unknown,sshState:'online'}),/已连接.*近 60 秒/)
  assert.match(remoteHint({...unknown,sshState:'local'}),/仅读本机/)
  assert.equal(speedSummary([one,{...remote,sshState:'partial'},{...unknown,sshState:'online'}],'active').total,114)
})

test('实时合计包含远程实测，未知行可见但不冒充 0',()=>{
  const rows=[one,remote,unknown,done]
  assert.deepEqual(pickRows(rows,'active'),[one,remote,unknown])
  assert.deepEqual(speedSummary(rows,'active'),{total:114,count:2})
  assert.equal(totalRate([one,remote,unknown]),114)
  assert.deepEqual(speedSummary([unknown],'active'),{total:null,count:0})
  assert.equal(labelState(unknown,30),'未计速')
  assert.equal(labelState(unknown,30,true),'等待重连')
})

test('远程会话按筛选范围合计，仅凭旧设备速率不能计入',()=>{
  const rows=[one,{...remote,finished:true},unknown]
  assert.equal(speedSummary(rows,'active').total,22)
  assert.equal(speedSummary(rows,'24').total,114)
  assert.deepEqual(speedSummary([{...unknown,rate:500}],'24'),{total:null,count:0})
  assert.deepEqual(speedSummary([{...remote,rate:0,minute_tokens:0}],'active'),{total:0,count:1})
  assert.equal(formatSpeed(speedSummary([{minute_tokens:2,rate:0},{...remote,minute_tokens:2,rate:0}],'active').total),'0.1')
})

test('默认优先有读数的会话，手动选中的远程会话保留',()=>{
  const rows=[unknown,one]
  assert.equal(refreshTable(rows,[],null).selected.key,one.key)
  assert.equal(refreshTable(rows,[],unknown.key).selected.key,unknown.key)
})

test('旧快照里的远程读数和目录均不进入本机列表或合计',()=>{
  const old={...two,device:'旧设备',minute_tokens:5520,rate:92}
  const rows=[one,done,old,directory]
  assert.deepEqual(pickRows(rows,'active'),[one])
  assert.deepEqual(pickRows(rows,'24'),[one,done])
  assert.deepEqual(speedSummary(rows,'active'),{total:22,count:1})
  assert.equal(speedSummary(rows,'24').total,121)
  assert.deepEqual(speedSummary([old,directory],'1'),{total:null,count:0})
  assert.equal(totalRate([directory,one,old]),22)
})

test('合计先叠加本机原始输出，再舍入，跳过缺少速度的行',()=>{
  const tiny={minute_tokens:2,rate:0}
  const summary=speedSummary([tiny,tiny,tiny,{rate:null}],'active')
  assert.equal(formatSpeed(summary.total),'0.1')
  assert.equal(summary.count,3)
  assert.equal(speedSummary([{minute_tokens:75,rate:1.2},directory],'1').total,1.2)
})

test('仪表合计所选范围内所有行，沿用近 60 秒窗口', () => {
  const rows=[{rate:3.2,minute_tokens:192},{rate:75.8,minute_tokens:4546},{rate:32.3,minute_tokens:1940},done]
  assert.equal(formatSpeed(totalRate(pickRows(rows,'active'))),'111.3')
  assert.equal(formatSpeed(totalRate(pickRows(rows,'24'))),'210.3')
})
test('多条低速会话先相加原始输出，最后只取一次小数', () => {
  const rows=Array.from({length:6},()=>({minute_tokens:2,rate:0,total:500,batch:110}))
  assert.equal(formatSpeed(totalRate(rows)),'0.2')
})
test('空列表和未知读数不冒充零速，有会话但窗口内没有输出显示零', () => {
  assert.equal(formatSpeed(totalRate([])),'—')
  assert.equal(formatSpeed(totalRate([{rate:null}])),'—')
  assert.equal(formatSpeed(totalRate([{minute_tokens:0,rate:0}])),'0.0')
})
test('旧快照和离线数据只带每行速度也可汇总', () => {
  assert.equal(formatSpeed(totalRate([one,two])),'53.0')
})
test('单行合计与服务端已取舍的行读数一致，包括恰好落在两档之间的值', () => {
  const single = {minute_tokens:75,rate:1.2}
  assert.equal(formatSpeed(totalRate([single])),formatSpeed(single.rate))
})

test('进行中排除已结束，时间视图保留已结束', () => {
  assert.deepEqual(pickRows([done,one], 'active'), [one])
  assert.equal(pickRows([done,one], '1').length, 2)
})
test('刷新速度和返回顺序发生变化时保留行序和选择', () => {
  const old = refreshTable([two, one], [], null)
  const fresh = refreshTable([{...one,rate:400}, two], old.rows, one.key)
  assert.deepEqual(fresh.rows.map(s => s.key), ['b','a'])
  assert.equal(fresh.selected.rate, 400)
})
test('会话消失时选择剩下的会话，列表为空时不显示上一会话', () => {
  assert.equal(refreshTable([two],[one],one.key).selected.key, two.key)
  assert.equal(refreshTable([],[one],one.key).selected, null)
})
test('待回报、空闲、活跃和结束分别显示', () => {
  assert.equal(labelState({...one,at:null},24), '待回报')
  assert.equal(labelState(one,65), '暂无更新')
  assert.equal(labelState(one,54), '有更新')
  assert.equal(labelState(done,28), '已结束')
})
test('缺计时不补零，回包缺失不标记为异名', () => {
  assert.deepEqual(recentRates(one), [0,8])
  assert.ok(modelIssue('名称不同') && !modelIssue('未采集'))
})

import { displayedTask, taskIdentity, splitName, emptyResults } from '../src/sessions.mjs'

test('同名会话保留项目名用于区分，不复制目录与读数',()=>{
  const identity=taskIdentity({key:'a',name:'刷新',project:'网店',cwd:'/private/path',rate:42})
  assert.equal(identity.project,'网店')
  assert.ok(!('cwd' in identity)&&!('rate' in identity))
})

test('结束或中止后仍跟随原会话，移出来源时不借用另一条读数',()=>{
  const a={key:'a',name:'A',rate:50,startedAt:15,secret:'raw'}
  const b={key:'b',name:'B',rate:24}
  const follow=taskIdentity(a)
  assert.equal('secret' in follow,false)
  for(const outcome of ['aborted','complete']){
    const ended={...a,finished:true,outcome}
    assert.equal(displayedTask([b],[b,ended],b,follow),ended)
  }
  const missing=displayedTask([b],[b],b,follow)
  assert.equal(missing.name,'A')
  assert.equal(missing.rate,undefined)
  assert.ok(missing.unavailable)
  assert.equal(displayedTask([b],[b],b,null),b)
  assert.equal(displayedTask([a,b],[a,b],a,follow),a)
})
test('收藏空态区分首次、超出时间和关键词，不丢掉原有筛选',()=>{
  assert.match(emptyResults({onlyPins:true,query:''},[],'active').text,/还没有收藏/)
  assert.equal(emptyResults({onlyPins:true,query:''},['a'],'active').expand,true)
  assert.equal(emptyResults({onlyPins:true,query:''},['a'],'24').expand,false)
  assert.match(emptyResults({onlyPins:true,query:'文档'},['a'],'active').text,/文档/)
})
test('标题保留可辨认尾部且组合还原原名',()=>{
  const name='修复订单导入页面在弱网重连之后保存失败的问题 · Windows 端'
  assert.equal(splitName(name).join(''),name)
  assert.equal(splitName(name)[1],'Windows 端')
  assert.equal(splitName('短标题')[0],'短标题')
})
