import { strToU8, zipSync } from 'fflate'
import { costs, cycleStatus, resetRemaining, weeklyTokens } from './quota.mjs'
import { lastDay } from './subscription.mjs'

export function pace(w,now) {
  if(w.expired||w.reset<=now) return {status:'expired',text:'等待新周期回报'}
  if(w.used>=100) return {status:'empty',text:'本期已用完'}
  if(Number.isFinite(w.end)&&now-w.end>900) return {status:'stale',text:'近期用量未更新，暂不预测'}
  if(![w.start,w.end,w.delta,w.total,w.used,w.reset,now].every(Number.isFinite)||
     w.incomplete||w.total<20||w.delta<5||w.end-w.start<300||now<w.end)
    return {status:'insufficient',text:w.incomplete?'记录不全，暂不预测':'样本不足，暂不预测'}
  const at=w.end+(100-w.used)*(w.end-w.start)/w.delta
  if(at<=now) return {status:'stale',text:'等待新的用量回报'}
  return at<w.reset?{status:'risk',at}:{status:'enough',text:'按近期用量，预计能用到重置'}
}

export function forecast(w,now) {
  return pace(w,now).at??null
}

export function dayPrice(row) {
  if('usd' in row) return row.usd
  const sum=costs(row.costs??[])
  return sum.count===row.count ? sum.usd : null
}

function summary(data) {
  const localTime=t=>new Date(t*1000).toLocaleString('zh-CN',{hour12:false})
  if(data.period) {
    const months=data.period==='months'
    return [
      ['Codex 侦探姬',months?'月度用量':'周额度周期',months?'每月 '+data.anchor+' 日起算':'按实际重置分段','本机与远程实测'],
      ['周期开始',months?'末日（含）':'结束或预计重置','状态','批次','已知输入（含缓存）','缓存读取','缓存写入',
        '输出','已知总 tokens','API 等值 USD','未计价批次','范围',months?'标准积分等值':'重置前剩余（%）'],
      ...data.items.map(c=>[months?c.start:localTime(c.start),months?lastDay(c.end):localTime(c.end),
        months?(c.active?'进行中':'已结束'):cycleStatus(c,data.now),c.count,c.inputs,c.cached,c.writes,c.tokens,
        c.count?(c.inputs??0)+c.tokens:null,c.usd,c.count-c.priced,
        c.partial||c.accounted<c.count?'部分记录':'已读记录',months?c.credits:resetRemaining(c,data.now)])
    ]
  }
  const {days,models,cycles=[]}=data.analysis
  const now=data.synced??data.end
  return [
    ['Codex 侦探姬',localTime(data.start),localTime(data.end)],
    ['日期','批次','输出 tokens','已核对','有差异','API 等值 USD','请求模型','未计价批次'],
    ...days.map(d=>[d.day,d.count,d.tokens,d.checked,d.diff,dayPrice(d),d.models.join(' / '),d.count-(d.priced??0)]),
    [],['请求模型','批次','输出 tokens','有计时','中位 tok/s','平均 tok/s','峰值 tok/s','已核对','有差异','API 等值 USD','未计价批次'],
    ...models.map(m=>[m.model,m.count,m.tokens,m.timed,m.median,m.avg,m.peak,m.checked,m.diff,m.usd,m.count-(m.priced??0)]),
    [],['周额度周期（与所选时段相交的整期）','结束或预计重置','状态','批次','输入（含缓存）','缓存读取','缓存写入','输出','总 tokens','API 等值 USD','未计价批次','范围','重置前剩余（%）'],
    ...cycles.map(c=>[localTime(c.start),localTime(c.end),cycleStatus(c,now),
      c.count,c.inputs,c.cached,c.writes,c.tokens,weeklyTokens(c),c.usd,c.count-c.priced,c.partial?'部分记录':'已读记录',
      resetRemaining(c,now)])
  ]
}

function xml(value) {
  return String(value).replace(/[\x00-\x08\x0b\x0c\x0e-\x1f]/g,'')
    .replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;')
}

// Single-sheet workbook with literal strings only. No formulas or external references.
function workbook(rows) {
  const base='http://schemas.openxmlformats.org/'
  const sheet=base+'spreadsheetml/2006/main'
  const rel=base+'officeDocument/2006/relationships'
  const link=(type,path)=>strToU8('<Relationships xmlns="'+base+'package/2006/relationships">'+
    '<Relationship Id="rId1" Type="'+rel+'/'+type+'" Target="'+path+'"/></Relationships>')
  const body=rows.map(row=>'<row>'+row.map(value=>Number.isFinite(value)?
    '<c><v>'+value+'</v></c>':'<c t="inlineStr"><is><t>'+xml(value??'—')+'</t></is></c>').join('')+'</row>').join('')
  return zipSync({
    '[Content_Types].xml':strToU8('<Types xmlns="'+base+'package/2006/content-types">'+
      '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'+
      '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'+
      '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>'),
    '_rels/.rels':link('officeDocument','xl/workbook.xml'),
    'xl/workbook.xml':strToU8('<workbook xmlns="'+sheet+'" xmlns:r="'+rel+'"><sheets>'+
      '<sheet name="监控报告" sheetId="1" r:id="rId1"/></sheets></workbook>'),
    'xl/_rels/workbook.xml.rels':link('worksheet','worksheets/sheet1.xml'),
    'xl/worksheets/sheet1.xml':strToU8('<worksheet xmlns="'+sheet+'"><cols><col min="1" max="13" width="23" customWidth="1"/></cols>'+
      '<sheetData>'+body+'</sheetData></worksheet>')
  })
}

export function reportFile(data,format) {
  const rows=summary(data)
  if(format==='xlsx') return workbook(rows)
  const cell=v=>{
    let text=String(v??'—')
    if(/^\s*[=+\-@]/.test(text)) text="'"+text
    return '"'+text.replaceAll('"','""')+'"'
  }
  return '\ufeff'+rows.map(row=>row.map(cell).join(',')).join('\r\n')
}
