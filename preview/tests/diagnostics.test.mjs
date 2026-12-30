import test from 'node:test'
import assert from 'node:assert/strict'
import {diagnosticRows, checkSummary, accountAdvice} from '../src/diagnostics.mjs'
import {defaults} from '../src/alerts.mjs'

const base={windows:true,prefs:defaults,watching:true,account:{state:'local',failures:0,threshold:10},
  health:{checks:{items:{git:{summary:'6 个进程',risk:true}}}},current:[],risks:[]}

test('Windows 列出 12 项，真实风险优先，汇总不泄露命令或文件路径',()=>{
  const rows=diagnosticRows(base)
  assert.equal(rows.length,12)
  assert.equal(new Set(rows.map(r=>r.id)).size,12)
  assert.equal(rows[0].id,'git')
  assert.equal(rows[0].group,'需要关注')
  assert.match(rows.find(r=>r.id==='account').status,/0.*10/)
})
test('Mac 和 Linux 隐藏 Windows 专属项目，关闭检查后不使用陈旧风险',()=>{
  const rows=diagnosticRows({...base,windows:false,prefs:{disabled:['diagnostic']}})
  assert.equal(rows.length,9)
  assert(!rows.some(r=>['account','sandbox','encoding'].includes(r.id)))
  assert(!rows.some(r=>r.risk))
})
test('账户风险只在有明确阈值时计算剩余次数，锁定后先说明解锁方式',()=>{
  assert.match(accountAdvice({failures:7,threshold:10}),/失败 7 次.*还差 3 次/)
  for(const threshold of [0,null,7,5])assert.doesNotMatch(accountAdvice({failures:7,threshold}),/还差|NaN/)
  assert.match(accountAdvice({locked:true,failures:null}),/解锁/)
})

test('压缩和账户提醒都能从清单中找到',()=>{
  const rows=diagnosticRows({...base,current:[{kind:'compact'}],account:{...base.account,item:{},failures:7}})
  assert.deepEqual(rows.filter(r=>r.risk).map(r=>r.id).sort(),['account','compact','git'])
})
test('未知、未开启与正常有独立状态',()=>{
  const rows=diagnosticRows({...base,account:{state:'unknown'},health:{}})
  assert.match(rows.find(r=>r.id==='account').status,/未知|无法/)
  assert.match(rows.find(r=>r.id==='config').status,/未开启|未检查/)
})

const readings={git:'0 个进程',mcp:'2 个 Node 进程',history:'7 条未归档',rules:'AGENTS.md',
  network:'未见连续断线',sandbox:'未见连续失败',trees:'1 个工作树',encoding:'查看保护规则'}
const checked={...base,health:{disk:{rows:[{size:32}]},checks:{at:10,items:Object.fromEntries(
  Object.entries(readings).map(([id,summary])=>[id,{summary}]))}}}
test('未能确认的账户排在正常项之前且不能给出全部正常的结论',()=>{
  const rows=diagnosticRows({...checked,account:{state:'unknown'}})
  assert.equal(rows[0].id,'account')
  assert.equal(checkSummary(rows).unavailable,1)
  assert.equal(checkSummary(rows).first,'account')
  assert.equal(checkSummary(rows).risks,0)
  assert.equal(checkSummary(diagnosticRows(checked)).unavailable,0)
  assert.equal(checkSummary(diagnosticRows({...checked,account:null})).pending,true)
})
test('同一项只统计一次，风险优先，监控关闭不计入失败',()=>{
  const health={...checked.health,disk:{rows:[{unavailable:true},{risk:true}]},config:{state:'unavailable'}}
  const items={...health.checks.items,network:{unavailable:true,summary:'暂无可用日志'}}
  const rows=diagnosticRows({...checked,watching:false,health:{...health,checks:{at:10,items}}})
  assert.deepEqual(rows.slice(0,3).map(row=>row.id),['disk','network','config'])
  assert.equal(checkSummary(rows).risks,1)
  assert.equal(checkSummary(rows).unavailable,2)
  assert.equal(checkSummary(diagnosticRows({...checked,watching:false,health,prefs:{disabled:['disk']}})).unavailable,1)
})
test('日常名称和简短状态隐藏技术细节，来源不明不指向某个服务',()=>{
  const rows=diagnosticRows(checked)
  assert.deepEqual(rows.filter(r=>['compact','git','mcp','trees','rules','encoding'].includes(r.id)).map(r=>r.name),
    ['任务反复整理上下文','后台资源占用','外部工具异常','项目副本异常','Codex 规则检查','中文乱码保护'])
  for(const row of rows)assert.doesNotMatch(row.name+row.status,/Git|工作树|MCP|Node|AGENTS/)
  const mcp=diagnosticRows({...base,health:{checks:{items:{mcp:{risk:true,summary:'26 个 Node 进程'}}}}})[0]
  assert.match(mcp.status,/来源待确认/)
  const waiting=diagnosticRows({...base,health:{checks:{items:{mcp:{pending:true,summary:'26 个 Node 进程'}}}}})
  assert.equal(waiting.find(row=>row.id==='mcp').status,'等待复查')
})
