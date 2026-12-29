import test from 'node:test'
import assert from 'node:assert/strict'
import { unzipSync, strFromU8 } from 'fflate'
import { demoPeriods, lastDay, monthDays, tokenLabel, monthlyMeter } from '../src/subscription.mjs'
import { reportFile } from '../src/insights.mjs'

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
    if(period==='months') assert.match(sheet,/标准积分等值/)
  }
})
