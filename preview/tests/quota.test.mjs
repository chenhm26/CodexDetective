import test from 'node:test'
import assert from 'node:assert/strict'
import { costs, project, allowance, budgets, demoQuota } from '../src/quota.mjs'
import { demoHistory } from '../src/history.mjs'

const sample = {model:'gpt-6.3-astra',count:100,long:0,inputs:2000000,cached:1000000,writes:0,output:1000000}
const meter = {minutes:10080,reset:100000,used:20,delta:10,sample:[sample],total:100}

test('没有有效的额度窗口时保留本地用量，等收到回报后再换算',()=>{
  for(const windows of [null,undefined,{},'bad',[null]]){
    assert.deepEqual(budgets({plan:'pro',windows}),budgets(null))
  }
  assert.equal(budgets({plan:'pro',windows:[],balance:0}).extra.value,0)
  assert.ok(budgets({plan:'pro',windows:[meter]}).included.value>0)
})

test('标准速率按输入减去缓存计价，推理输出只统计一次',()=>{
  const c=costs([{...sample,reasoning:700000}])
  assert.equal(c.usd,48.4)
  assert.equal(c.credits,1210)
  assert.equal(c.output,1000000)
})

test('每笔独立选择长上下文 API 价格，积分没有写入附加费',()=>{
  const long={...sample,long:1,writes:500000}
  assert.equal(costs([long]).usd,78.8)
  assert.equal(costs([long]).credits,1210)
  assert.ok(Math.abs(costs([sample,long]).usd-127.2)<1e-9)
})

test('缺失样本、未知费率、过期和采样不足不会伪造官方数字',()=>{
  for(const change of [{total:110},{delta:2},{sample:[{...sample,model:'unknown'}]},
    {expired:true},{incomplete:true},{total:3,sample:[{...sample,count:3}]}]){
    assert.equal(allowance({...meter,...change}).value,null)
  }
  assert.equal(costs([{...sample,model:'other'}]).usd,null)
  assert.equal(allowance({...meter,used:100}).value,0)
  assert.equal(project([],100)[0].batches,null)
  assert.equal(project([sample],null)[0].remainingUsd,null)
})

test('以同窗消耗估算剩余工作量，所有模型复用同一份预算',()=>{
  const budget=allowance(meter)
  assert.equal(budget.value,9680)
  const rows=project([sample],budget.value)
  const astra=rows.find(r=>r.model==='gpt-6.3-astra')
  const sol=rows.find(r=>r.model==='gpt-6.2-sol')
  assert.equal(astra.batches,800)
  assert.equal(astra.remainingOutput,8000000)
  assert.equal(astra.remainingUsd,387.2)
  assert.equal(sol.batches,3200)
  assert.equal(project([sample],0)[0].batches,0)
})

test('双窗口取先耗尽的额度，额外积分独立折算',()=>{
  const report={plan:'plus',windows:[meter,{...meter,minutes:300,used:80}],balance:230}
  const b=budgets(report)
  assert.equal(b.included.value,2420)
  assert.equal(b.extra.value,230)
  assert.equal(budgets({...report,windows:[meter,{...meter,expired:true}]}).included.value,null)
  assert.equal(budgets(null).included.value,null)
  assert.equal(budgets({...report,balance:null}).extra.value,null)
})

test('多机历史样本只计算一次，不能用跨重置的样本金额冒充套餐余量',()=>{
  const period=[{...sample,count:80,inputs:1600000,cached:800000,output:800000},
    {...sample,count:20,inputs:400000,cached:200000,output:200000}]
  const w={...meter,delta:1,used:2,total:30,remoteCount:12}
  const budget=budgets({plan:'pro',balance:605,windows:[w]})
  assert.match(budget.included.reason,/1 个百分点.*30 批/)
  assert.equal(project(period,budget.included.value)[0].usd,48.4)
  assert.equal(project(period,budget.included.value)[0].remainingUsd,null)
  assert.equal(project(period,budget.extra.value)[0].batches,50)
})

test('远程样本未核实时暂停套餐估算，独立的额外积分仍可用',()=>{
  const w={...meter,incomplete:true,remoteIncomplete:true}
  const b=budgets({plan:'pro',balance:49,windows:[w]})
  assert.match(b.included.reason,/远程/)
  assert.equal(b.included.value,null)
  assert.equal(b.extra.value,49)
})

test('离线示例用所选区间的实际示例批数，不混入用户记录',()=>{
  const d=demoHistory({hours:'1',key:'',kind:'all',page:1,size:20})
  const q=demoQuota(d)
  assert.equal(costs(q.period).count,d.total.count)
  assert.equal(costs(q.period).output,d.total.tokens)
  assert.ok(budgets(q.report).included.value>0)
})

test('历史费率按每批所属版本和输入档位计算，未知价格不当作零',()=>{
  const editions=new Map([
    ['old',{standardLimit:100,models:{m:{short:[1,.1,5,1.25],long:[2,.2,8,2.5],credits:[25,1,125]}}}],
    ['new',{standardLimit:200,models:{m:{short:[3,.4,7,4.25],long:[6,.8,10,8.5],credits:[75,3,175]}}}]
  ])
  const g={model:'m',count:1,inputs:150,cached:50,writes:10,output:20,long:0,floor:101}
  const period=[{...g,edition:'old'},{...g,edition:'new'}]
  const old=90*2+50*.2+20*8+10*2.5
  const next=90*3+50*.4+20*7+10*4.25
  assert.equal(costs(period,null,'history',editions).usd,(old+next)/1e6)
  assert.equal(costs(period,null,'old',editions).usd,2*old/1e6)
  assert.equal(costs(period,null,'new',editions).usd,2*next/1e6)
  assert.equal(costs([g],null,'history',editions).usd,null)
  assert.equal(costs([g],null,'unknown',editions).credits,null)
  assert.equal(costs(period,null,'history',editions).credits,(100*100+50*4+20*300)/1e6)
  assert.equal(costs([{...period[0],output:0,inputs:0,writes:0,cached:0,floor:0}],null,'history',editions).usd,0)
})

test('旧价格只改变历史样本，剩余预算始终按现价估算',()=>{
  const current=project([sample],9680)
  const historic=project([{...sample,edition:null}],9680,'history')
  assert.equal(historic[0].usd,null)
  assert.equal(historic[0].remainingUsd,current[0].remainingUsd)
  assert.equal(historic[0].batches,current[0].batches)
})
