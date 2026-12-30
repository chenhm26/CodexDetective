import test from 'node:test'
import assert from 'node:assert/strict'
import { unzipSync, strFromU8 } from 'fflate'
import { demoPeriods, lastDay, monthDays, tokenLabel, monthlyMeter, quotaCheckText } from '../src/subscription.mjs'
import { reportFile } from '../src/insights.mjs'

test('核对时间只取主动查询结果，断线和旧回报不标记为刚刚更新',()=>{
  assert.equal(quotaCheckText({state:'ok',checked:100},String),'上次核对 100')
  assert.equal(quotaCheckText({state:'checking',checked:100},String),'正在核对额度…')
  assert.match(quotaCheckText({state:'failed',checked:100},String),/失败.*上次核对 100/)
  assert.match(quotaCheckText({state:'account'},String),/账号/)
  assert.match(quotaCheckText({state:'delayed'},String),/旧/)
  assert.doesNotMatch(quotaCheckText({state:'unavailable'},String),/上次核对/)
})

test('local month dates include leap day and keep missing days distinct from zero',()=>{
  const days=monthDays({start:'2024-02-28',end:'2024-03-02'},[{day:'2024-02-29',count:1,tokens:0}])
  assert.deepEqual(days.map(d=>[d.day,d.count]),[['2024-02-28',undefined],['2024-02-29',1],['2024-03-01',undefined]])
  assert.equal(lastDay('2024-03-01'),'2024-02-29')
  assert.equal(lastDay('2025-01-01'),'2024-12-31')
})

test('included cached tokens are not counted twice and incomplete totals are marked',()=>{
  const row={count:10,accounted:10,inputs:12345,cached:5000,tokens:4}
  assert.equal(tokenLabel(row),'12,349')
  assert.equal(tokenLabel({...row,partial:true}),'≥ 12,349')
  assert.equal(tokenLabel({...row,inputs:null,accounted:0}),'≥ 4')
  assert.equal(tokenLabel({count:0,tokens:0}),'—')
})

test('official remaining monthly percentage is never inferred from weekly limits or API dollars',()=>{
  const m={remaining:0,unit:'usd',limit:500,used:500,reset:10}
  assert.equal(monthlyMeter(null,1),null)
  assert.equal(monthlyMeter(m,1).remaining,0)
  assert.equal(monthlyMeter(m,10).remaining,null)
  assert.equal(monthlyMeter({...m,unlimited:true,remaining:null},9).expired,false)
  assert.equal(monthlyMeter({...m,unlimited:true,remaining:null},10).expired,true)
})

test('offline billing date changes grouping without dropping usage',()=>{
  const calendar=demoPeriods({view:'months'})
  const billing=demoPeriods({view:'months',anchor:31})
  assert.equal(calendar.current.start,'2026-12-01')
  assert.equal(billing.current.start,'2026-11-30')
  assert.equal(billing.current.end,'2026-12-31')
  const total=r=>r.items.reduce((n,x)=>n+x.count,0)
  assert.equal(total(calendar),total(billing))
  assert.equal(total({items:billing.days}),billing.current.count)
})

test('subscription reports include complete periods, counters and coverage only',()=>{
  for(const period of ['months','weeks']){
    const data={...demoPeriods({view:period+'_export',anchor:15}),period}
    data.items[0].partial=true
    data.items[0].session='private-name'
    data.items[0].priced--
    const csv=reportFile(data,'csv')
    assert.match(csv,/部分记录/)
    assert.match(csv,/本机与远程/)
    assert.match(csv,/未计价批次/)
    assert.ok(csv.includes(String(data.items.at(-1).usd)))
    assert.ok(!csv.includes('private-name'))
    const sheet=strFromU8(unzipSync(reportFile(data,'xlsx'))['xl/worksheets/sheet1.xml'])
    assert.ok(sheet.includes(period==='months'?'月度用量':'周额度周期'))
    if(period==='months') {
      assert.match(sheet,/标准积分等值/)
      assert.doesNotMatch(csv+sheet,/重置前剩余/)
    }
  }
})

test('周报和统计报表导出重置前剩余，区分进行中、用完、提前重置与缺失',()=>{
  const items=[
    {start:500,end:800,reset:800,remainingAtReset:89},
    {start:400,end:500,reset:500,remainingAtReset:0},
    {start:300,end:400,reset:700,early:true,remainingAtReset:26.6},
    {start:200,end:300,reset:600,remainingAtReset:10},
    {start:100,end:200,reset:200}
  ]
  for(const data of [{period:'weeks',now:600,items},
    {start:0,end:600,synced:600,analysis:{days:[],models:[],cycles:items}}]){
    const csv=reportFile(data,'csv').split('\r\n')
    assert.match(csv.at(-6),/重置前剩余（%）/)
    assert.deepEqual(csv.slice(-5).map(line=>line.split(',').at(-1)),['"—"','"0"','"26.6"','"—"','"—"'])
    const sheet=strFromU8(unzipSync(reportFile(data,'xlsx'))['xl/worksheets/sheet1.xml'])
    assert.match(sheet,/重置前剩余（%）/)
    assert.match(sheet,/<v>26\.6<\/v><\/c><\/row>/)
    assert.match(sheet,/<v>0<\/v><\/c><\/row>/)
  }
})
