import test from 'node:test'
import assert from 'node:assert/strict'
import { diagnostic, historyEntry } from '../src/history.mjs'

test('从实时页查异常默认看本机全部，从提醒进入只定位指定会话',()=>{
  const session={name:'A',key:'abc'}
  assert.equal(historyEntry(3,session).session,null)
  assert.equal(historyEntry(1,session).session,session)
  assert.equal(historyEntry(3,session,session).session,session)
  assert.equal(historyEntry(1,{...session,origin:'remote-control'}).confirmLocal,true)
})

test('桌面远程会话直接进入自己的请求明细，异常仍限本机',()=>{
  const row={key:'r',name:'任务',origin:'remote-control',device:'远程 A',supportsHistory:true}
  assert.deepEqual(historyEntry(1,row),{session:row})
  assert.equal(historyEntry(3,row).confirmLocal,true)
  assert.equal(historyEntry(2,row).session,null)
})

test('脱敏复制只包含时间、数值和固定结论，禁止传入任意日志字段',()=>{
  const summary=diagnostic({at:100,tokens:340,batch:40,category:'diff',source:'private',
    key:'private',name:'private',requested:'private',reported:'private',status:'private'})
  assert.doesNotMatch(summary,/private/)
  assert.match(summary,/40.0 tok\/s/)
  assert.match(summary,/名称不同/)
})

test('会话按金额排序后再分页',()=>{
  const q={view:'sessions',hours:24,size:2,sort:'usd'}
  const rows=[1,2,3].flatMap(page=>demoHistory({...q,page}).sessions.map(s=>s.usd))
  assert.deepEqual(rows,rows.slice().sort((a,b)=>b-a))
})

test('项目先汇总所有会话再排序分页，点击项目只统计该项目的会话',()=>{
  const q={view:'projects',hours:24,size:2,sort:'tokens'}
  const first=demoHistory(q)
  const last=demoHistory({...q,page:999})
  assert.equal(first.projects.length,2)
  assert.equal(first.filtered,4)
  assert.deepEqual(first.total,last.total)
  const projects=[...first.projects,...last.projects]
  assert.equal(projects.reduce((sum,p)=>sum+p.sessionCount,0),6)
  assert.equal(projects.reduce((sum,p)=>sum+p.tokens,0),first.total.tokens)
  assert.deepEqual(projects,projects.slice().sort((a,b)=>b.tokens-a.tokens))
  for(const p of projects) {
    const detail=demoHistory({...q,view:'sessions',project:p.key,size:20})
    assert.equal(detail.filtered,p.sessionCount)
    for(const field of Object.keys(detail.total)) assert.equal(detail.total[field],p[field])
  }
  const hour=demoHistory({...q,hours:1,size:20})
  assert.equal(hour.filtered,3)
  assert.equal(hour.projects.some(p=>p.key==='unknown'),false)
  assert.equal(demoHistory({...q,view:'sessions',project:'not-found'}).total.count,0)
})

test('项目用量按选定时段计算，导出和其他维度不附带项目名',()=>{
  const q={view:'projects',hours:24,size:20}
  const {start,end,projects}=demoHistory(q)
  const empty=demoHistory({...q,start,end:start+1})
  assert.deepEqual(empty.projects,[])
  const brief=demoHistory({...q,start:end-10,end})
  assert.equal(brief.projects.reduce((sum,p)=>sum+p.count,0),brief.total.count)
  for(const view of ['sessions','daily','models','performance','export']) {
    const data=demoHistory({...q,view})
    assert.ok(projects.every(p=>!JSON.stringify(data).includes(p.name)))
  }
})
import { coverage, historyWindow, demoHistory, historyParams, describeChecks, issueCount } from '../src/history.mjs'

test('没有可核对回包时不给出零差异结论',()=>{
  const total={count:4,matched:0,diff:0,missing:4,unknown:0}
  assert.equal(coverage(total),'—')
  assert.equal(issueCount(total),0)
  assert.match(describeChecks(total),/未采集/)
  assert.doesNotMatch(describeChecks(total),/无差异/)
  assert.match(describeChecks({...total,count:0}),/暂无回报/)
  assert.equal(coverage({...total,matched:2,diff:1,missing:1}),'75%')
})

test('自定义范围按本地自然日处理，起止倒置时停止请求',()=>{
  const day='2026-12-20'
  const bounds=historyWindow({hours:'custom',from:day,to:day})
  assert.equal(bounds.start,new Date(2026,11,20).getTime()/1000)
  assert.equal(bounds.end,new Date(2026,11,21).getTime()/1000)
  assert.equal(historyWindow({hours:'custom',from:'2026-12-21',to:day}),null)
})

test('翻到下一页时固定时间范围与会话，避免新回报挤动行',()=>{
  const values=historyParams({hours:'24'},{page:2,size:20,snapshot:{start:200,end:400}},'A','issues')
  assert.deepEqual(values,{view:'calls',page:2,size:20,start:200,end:400,key:'A',kind:'issues'})
  assert.deepEqual(historyParams({hours:'24'},{page:1,size:50},'','all','models'),
    {view:'models',hours:'24',key:'',kind:'all',page:1,size:50})
})

test('统计按当前维度分页，切页时汇总不变，导出仍含整个时段',()=>{
  const q={view:'sessions',hours:24,page:1,size:2,key:'',kind:'all'}
  const first=demoHistory(q)
  const last=demoHistory({...q,page:99})
  assert.equal(first.filtered,6)
  assert.equal(first.sessions.length,2)
  assert.equal(last.page,3)
  assert.equal(first.total.count,132)
  assert.deepEqual(first.total,last.total)
  assert.equal(first.items.length,0)
  assert.equal(first.models.length,0)
  assert.notEqual(first.sessions[0].key,last.sessions[0].key)
  const models=demoHistory({...q,view:'models'})
  assert.equal(models.models.length,2)
  assert.equal(models.sessions.length,0)
  const daily=demoHistory({...q,view:'daily'})
  const speed=demoHistory({...q,view:'performance'})
  const exported=demoHistory({...q,view:'export'})
  assert.equal(daily.filtered,1)
  assert.deepEqual(daily.analysis.days,exported.analysis.days)
  assert.deepEqual(speed.analysis.models,exported.analysis.models)
  const issues=demoHistory({...q,view:'calls',kind:'issues',size:1})
  assert.equal(issues.filtered,2)
  assert.equal(issues.sessions.length,1)
  assert.equal(demoHistory({...q,view:'choices'}).sessions.length,6)
})

test('示例明细支持已结束会话、按状态筛选、分页和跨会话汇总',()=>{
  const q={hours:24,page:1,size:20,key:'',kind:'all'}
  const a=demoHistory(q)
  const b=demoHistory({...q,key:a.sessions[0].key})
  assert.equal(a.total.count,a.sessions.reduce((n,s)=>n+s.count,0))
  assert.equal(a.models.reduce((n,s)=>n+s.count,0),a.total.count)
  assert.equal(b.items.length,20)
  assert.ok(b.pages>1)
  assert.ok(a.sessions.some(s=>s.finished))
  const issues=demoHistory({...q,kind:'issues'})
  assert.equal(issues.filtered,a.total.diff+a.total.unknown)
  assert.equal(issues.filtered,issueCount(a.total))
  assert.ok(issues.filtered>0 && issues.items.every(x=>['diff','unknown'].includes(x.category)))
  const missing=demoHistory({...q,kind:'missing'})
  assert.equal(missing.filtered,a.total.missing)
  assert.ok(missing.filtered>0)
  const onlyMissing=demoHistory({...q,kind:'issues',key:missing.items[0].key})
  assert.equal(onlyMissing.filtered,0)
})
