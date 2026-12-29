import test from 'node:test'
import assert from 'node:assert/strict'
import { resetSummary, eventLabel, timeUntil } from '../src/resets.mjs'

const forecast={type:'announced', time:1798502400, deadline:true, plan:'plus'}
const bulletin={state:'ok', events:[], forecast}
const format=t=>t===forecast.time?'12-29 08:00':'12-28 08:00'
const day={type:'day',dayStart:1798531200,dayEnd:1798617600}

test('周额度倒计时按真实剩余时间显示，不跳到下一个周期',()=>{
  assert.equal(timeUntil(0), '待更新')
  assert.equal(timeUntil(9), '不到 1 分钟')
  assert.equal(timeUntil(61*60), '1 小时 1 分')
  assert.equal(timeUntil(308880), '3 天 13 小时')
})

test('提前预告明确最迟时间，不承诺个人到账',()=>{
  const info=resetSummary(bulletin,'plus',format)
  assert.equal(info.announced,true)
  assert.match(info.label,/最迟.*12-29 08:00/)
  assert.match(info.reason,/账号/)
})

test('其他套餐的预告仅作说明，不触发当前账号提醒',()=>{
  const info=resetSummary(bulletin,'pro',format)
  assert.equal(info.announced,false)
  assert.match(info.label,/Plus/)
})

test('只有日期时提示已有预告，标明推算时区，不给具体钟点',()=>{
  const info=resetSummary({...bulletin,forecast:day},'pro',format)
  assert.equal(info.announced,true)
  assert.equal(info.label,'已预告再次重置')
  assert.match(info.reason,/美西.*12-29/)
  assert.match(info.badge,/待定/)
  assert.doesNotMatch(info.label+info.reason,/最迟|\d:\d\d|暂无下一次/)
  const other=resetSummary({...bulletin,forecast:{...day,plan:'plus'}},'pro',format)
  assert.equal(other.announced,false)
  for(const state of ['offline','checking','stale']){
    assert.equal(resetSummary({state,forecast:day},'pro',format).announced,false)
  }
})

test('依据显示本机覆盖的日期，次日零点不计入当天',()=>{
  const event={...day,kind:'notice'}
  const local=at=>at<day.dayStart+28800?'12-29 16:00':'12-30 15:59'
  assert.match(eventLabel(event,local),/美西.*12-29.*本机.*12-29 至 12-30/)
  const pacific=at=>at<day.dayEnd?'12-29 23:59':'12-30 00:00'
  assert.doesNotMatch(eventLabel(event,pacific),/12-30/)
})

test('近期节奏只给低置信度的关注时间',()=>{
  const info=resetSummary({...bulletin,forecast:{type:'pattern',time:forecast.time}},'pro',format)
  assert.equal(info.announced,false)
  assert.match(info.badge,/低/)
  assert.match(info.reason,/24 小时/)
  assert.match(info.label,/12-29 08:00/)
})

test('断线、服务数据过期或仍在检查时不显示预测时间',()=>{
  for(const state of ['offline','checking','stale']){
    const info=resetSummary({...bulletin,state},'plus',format)
    assert.equal(info.announced,false)
    assert.doesNotMatch(info.label,/08:00/)
  }
})

test('发卡、已执行信号和过往预告分别显示，缺少下一次预告就留空',()=>{
  assert.match(eventLabel({kind:'credit'},format),/重置卡/)
  assert.match(eventLabel({kind:'signal'},format),/执行/)
  assert.match(eventLabel({kind:'announcement',target:forecast.time},format),/12-29 08:00/)
  assert.match(resetSummary({...bulletin,forecast:null},'pro',format).label,/暂无/)
})

test('提示只显示重置情况和恢复方式',()=>{
  assert.equal(resetSummary(bulletin,'plus',format).badge,'提前预告')
  const local=resetSummary({state:'offline',reason:'runtime'},'pro',format)
  assert.match(local.label,/组件/)
  const offline=resetSummary({state:'offline',reason:'network'},'pro',format)
  assert.match(offline.reason,/自动重试/)
})
