import test from 'node:test'
import assert from 'node:assert/strict'
import { resetSummary, eventLabel, timeUntil } from '../src/resets.mjs'

const forecast={type:'announced', time:1798502400, deadline:true, plan:'plus'}
const bulletin={state:'ok', events:[], forecast}
const atOffset=hours=>at=>new Date((at+hours*3600)*1000).toISOString().slice(5,16).replace('T',' ')
const format=atOffset(8)
const day={type:'day',dayStart:1798531200,dayEnd:1798617600}
const estimate={start:1798585200,end:1798592400,model:'gpt-6.3-astra'}

test('账号确认新周期后收起旧预告，保留下一次预告',()=>{
  const applied={...bulletin,forecast:null,restoredAt:estimate.start}
  assert.deepEqual(resetSummary(applied,'pro',format),
    {label:'本周额度已重置',reason:'12-30 07:00 开始新周期',announced:false})
  assert.equal(resetSummary({...applied,forecast:day},'pro',format).announced,true)
})

test('日期已预告但推理无结论时单列历史参考，不当成 AI 给出的时间',()=>{
  const referenceWindow={start:1798581600,end:1798588800,days:2}
  const feed={...bulletin,forecast:{...day,referenceWindow}}
  const info=resetSummary(feed,'pro',format)
  assert.equal(info.label,'12-30 06:00 至 08:00')
  assert.equal(info.badge,'历史参考')
  assert.match(info.reason,/日期已预告.*低置信度/)
  assert.equal(info.announced,true)
  assert.ok(!info.estimated)
  assert.equal(resetSummary(feed,'pro',atOffset(-8)).label,'12-29 14:00 至 16:00')
})

test('收到执行信号后由 AI 复核下次时间，保持未预告、低置信度和套餐限制',()=>{
  const feed={...bulletin,forecast:{type:'signal',estimate,plan:'pro'}}
  const info=resetSummary(feed,'pro',format)
  assert.equal(info.label,'12-30 07:00 至 09:00')
  assert.equal(info.announced,false)
  assert.equal(info.badge,'低置信度')
  assert.match(info.reason,/未预告.*复核/)
  assert.equal(resetSummary(feed,'pro',atOffset(-8)).label,'12-29 15:00 至 17:00')
  assert.equal(resetSummary(feed,'plus',format).label,'暂无下一次预告')
})

test('预告日期和 AI 推测的时段分开标记，时段跟随本机时区',()=>{
  const feed={...bulletin,forecast:{...day,estimate}}
  const info=resetSummary(feed,'pro',format)
  assert.equal(info.label,'12-30 07:00 至 09:00')
  assert.equal(info.badge,'低置信度')
  assert.equal(info.announced,true)
  assert.match(info.reason,/日期已预告.*AI/)
  assert.equal(resetSummary(feed,'pro',atOffset(-8)).label,'12-29 15:00 至 17:00')
  assert.equal(resetSummary(feed,'pro',atOffset(0)).label,'12-29 23:00 至 12-30 01:00')
})

test('推理时段不能变成确定预告，不能覆盖套餐限制或具体时刻',()=>{
  const pattern=resetSummary({...bulletin,forecast:{type:'pattern',time:estimate.start+3600,estimate}},'pro',format)
  assert.equal(pattern.announced,false)
  assert.equal(pattern.label,'12-30 07:00 至 09:00')
  assert.match(pattern.reason,/未预告/)
  const restricted={...bulletin,forecast:{...day,estimate,plan:'plus'}}
  assert.equal(resetSummary(restricted,'pro',format).announced,false)
  assert.equal(resetSummary({...bulletin,forecast:{...forecast,estimate}},'plus',format).label,'最迟 12-29 08:00')
})

test('周额度倒计时按真实剩余时间显示，不跳到下一个周期',()=>{
  assert.equal(timeUntil(0), '待更新')
  assert.equal(timeUntil(9), '不到 1 分钟')
  assert.equal(timeUntil(61*60), '1 小时 1 分')
  assert.equal(timeUntil(308880), '3 天 13 小时')
})

test('提前预告明确最迟时间，不承诺个人到账',()=>{
  const info=resetSummary(bulletin,'plus',format)
  assert.equal(info.announced,true)
  assert.equal(info.label,'最迟 12-29 08:00')
  assert.match(info.reason,/账号/)
})

test('有具体预告时刻时只显示换算后的本机时间',()=>{
  const timed={...bulletin,forecast:{...forecast,deadline:false}}
  assert.equal(resetSummary(timed,'plus',atOffset(-8)).label,'预计 12-28 16:00')
})

test('其他套餐的预告仅作说明，不触发当前账号提醒',()=>{
  const info=resetSummary(bulletin,'pro',format)
  assert.equal(info.announced,false)
  assert.match(info.label,/Plus/)
})

test('只有日期时按周重置的本机格式显示预告时段，具体时刻仍待定',()=>{
  const info=resetSummary({...bulletin,forecast:day},'pro',format)
  assert.equal(info.announced,true)
  assert.equal(info.label,'12-29 16:00 至 12-30 15:59')
  assert.equal(info.badge,'时刻待定')
  assert.match(info.reason,/预告.*本机时间/)
  assert.doesNotMatch(info.label+info.reason,/最迟|美西|暂无下一次/)
})

test('不向其他套餐或同步异常的用户展示预告时段',()=>{
  const other=resetSummary({...bulletin,forecast:{...day,plan:'plus'}},'pro',format)
  assert.equal(other.announced,false)
  assert.doesNotMatch(other.label,/16:00/)
  for(const state of ['offline','checking','stale']){
    const info=resetSummary({state,forecast:day},'pro',format)
    assert.equal(info.announced,false)
    assert.doesNotMatch(info.label,/16:00/)
  }
})

test('依据保留原日期并显示同一时段，美西当天不含次日零点',()=>{
  const event={...day,kind:'notice'}
  assert.match(eventLabel(event,format),/美西.*12-29.*本机.*12-29 16:00 至 12-30 15:59/)
  const pacific=atOffset(-8)
  assert.equal(resetSummary({...bulletin,forecast:day},'pro',pacific).label,'12-29 00:00 至 12-29 23:59')
  assert.doesNotMatch(eventLabel(event,pacific),/12-30/)
})

test('夏令时切换时以预告的实际边界为准',()=>{
  const spring={type:'day',dayStart:Date.UTC(2026,2,8,8)/1000,dayEnd:Date.UTC(2026,2,9,7)/1000}
  const fall={type:'day',dayStart:Date.UTC(2026,10,1,7)/1000,dayEnd:Date.UTC(2026,10,2,8)/1000}
  assert.equal(resetSummary({...bulletin,forecast:spring},'pro',format).label,'03-08 16:00 至 03-09 14:59')
  assert.equal(resetSummary({...bulletin,forecast:fall},'pro',format).label,'11-01 15:00 至 11-02 15:59')
})

test('缺少时段边界时保留预告，不猜测重置时刻',()=>{
  const partial={type:'day',dayStart:day.dayStart}
  const info=resetSummary({...bulletin,forecast:partial},'pro',format)
  assert.equal(info.label,'已预告再次重置')
  assert.equal(info.badge,'时刻待定')
  assert.doesNotMatch(eventLabel({...partial,kind:'notice'},format),/\d:\d\d/)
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
