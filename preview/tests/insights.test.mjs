import test from 'node:test'
import assert from 'node:assert/strict'
import {unzipSync,strFromU8} from 'fflate'
import {forecast, pace, reportFile} from '../src/insights.mjs'
import {demoHistory} from '../src/history.mjs'
import {demoQuota, formatUSD, weeklyTokens, priceHint} from '../src/quota.mjs'

test('费用区分未知、零、小额和仅部分批次计价',()=>{
  assert.equal(formatUSD(null),'—')
  assert.equal(formatUSD(0),'$0.00')
  assert.equal(formatUSD(.000001),'$0.000001')
  assert.equal(formatUSD(.000000005),'< $0.000001')
  assert.match(priceHint({count:20,priced:19,usd:5}),/1 批未计价/)
  assert.equal(weeklyTokens({inputs:150,cached:100,tokens:40,accounted:1,count:1}),190)
  assert.equal(weeklyTokens({inputs:null,tokens:40,accounted:0,count:1}),null)
})

test('同一批离线用量在明细、汇总和周周期报表内一致',()=>{
  const options={hours:360,size:100,page:1,view:'export'}
  const data=demoHistory(options)
  const sum=key=>data.analysis[key].reduce((s,r)=>s+r.usd,0)
  assert.ok(data.total.usd>0)
  assert.equal(data.total.priced,data.total.count)
  assert.equal(sum('days'),data.total.usd)
  assert.equal(sum('models'),data.total.usd)
  const detail=demoHistory({...options,view:'calls'})
  assert.ok(detail.items.every(r=>r.usd>0))
  const quota=demoQuota(data)
  assert.ok(quota.cycles.length>=2)
  const csv=reportFile(data,'csv')
  assert.match(csv,/周额度周期/)
  assert.match(csv,/API 等值 USD/)
  assert.match(csv,/提前重置/)
  const sheet=strFromU8(unzipSync(reportFile(data,'xlsx'))['xl/worksheets/sheet1.xml'])
  assert.ok(sheet.includes('周额度周期')&&sheet.includes(String(data.total.usd)))
})

test('本机报告不含设备列，未采集批次不记为差异',()=>{
  const data={start:1,end:100,analysis:{days:[],models:[
    {model:'test-model',count:5,tokens:123,checked:0,diff:0,missing:5}]}}
  const csv=reportFile(data,'csv')
  assert.ok(csv.includes('test-model'))
  assert.doesNotMatch(csv,/设备|远程/)
  assert.match(csv,/test-model[^\n]*,"0","0"/)
})

test('额度预测需要足够样本且在重置前耗尽',()=>{
  const w={used:90,start:100,end:3700,delta:10,total:30,reset:20000}
  assert.equal(forecast(w,3700),7300)
  assert.equal(pace({...w,reset:7000},3700).status,'enough')
  assert.equal(pace({...w,delta:1},3700).status,'insufficient')
  assert.equal(pace({...w,used:100},3700).status,'empty')
  assert.equal(pace(w,5000).status,'stale')
  for(const patch of [{incomplete:true},{expired:true},{total:1},{delta:2},{reset:7200},{end:110}])
    assert.equal(forecast({...w,...patch},3700),null)
  assert.equal(forecast(w,5000),null)
})

test('两种导出仅包含汇总，CSV 过滤公式，Excel 含真实工作表',()=>{
  const data={start:1,end:100,sessions:[{name:'private-title'}],analysis:{days:[],models:[
    {model:'=DANGEROUS',count:5,median:42,avg:40,peak:77}]}}
  const csv=reportFile(data,'csv')
  assert.ok(csv.includes("'=DANGEROUS"))
  assert.ok(!csv.includes('private-title'))
  const zip=unzipSync(reportFile(data,'xlsx'))
  const sheet=strFromU8(zip['xl/worksheets/sheet1.xml'])
  assert.match(sheet,/DANGEROUS/)
  assert.doesNotMatch(sheet,/private-title|<f>/)
})
