// A completion outside a filtered list is reachable by keyboard in both directions.
async page=>{
  const button=name=>page.getByRole('button',{name,exact:true})
  const search=page.getByRole('searchbox')
  let time=Math.floor(await page.evaluate(()=>Date.now()/1000))
  const rows=Array.from({length:18},(_,i)=>({
    key:String(i+1).padStart(16,'0'),name:i?'文档 '+i:'月报',rate:45-i,
    minute_tokens:(45-i)*60,finished:false,startedAt:time-36,at:time-4,recent:[]
  }))
  const meter={plan:'pro',minutes:10080,at:time,used:86}
  await page.route('**/sessions/*',r=>r.fulfill({json:{rows,time,meter}}))
  await page.route('**/history?*',r=>r.fulfill({json:{ready:true,synced:time,days:[],items:[],page:1,pages:1,
    current:{start:'2026-12-01',end:'2027-01-01',count:0,priced:0},
    report:{at:meter.at,plan:'pro',windows:[{...meter,reset:time+3600}]}}}))
  try{
    await page.setViewportSize({width:900,height:640})
    await page.reload()
    await button('月报').waitFor()
    await search.fill('文档')
    const list=page.locator('.scroll')
    await list.evaluate(el=>el.scrollTop=135)
    Object.assign(rows[0],{finished:true,endedAt:++time,outcome:'complete'})
    await button('1 条提醒').click()
    await page.locator('.alert-item.done').press('Enter')
    await page.waitForFunction(()=>document.activeElement?.getAttribute('aria-label')==='月报')
    const rect=await button('月报').boundingBox(),view=await list.boundingBox()
    if(rect.y<view.y||rect.y+rect.height>view.y+view.height+1) throw Error('提醒目标在屏幕外')
    await button('提醒与偏好').waitFor()
    await list.evaluate(el=>el.scrollTop=0)
    await page.waitForResponse(r=>r.url().includes('/sessions/'))
    if(await list.evaluate(el=>el.scrollTop)) throw Error('轮询重置滚动位置')
    await button('返回原筛选').click()
    await page.waitForFunction(()=>document.querySelector('.scroll')?.scrollTop===135)
    if(await search.inputValue()!=='文档'||await button('进行中').getAttribute('aria-pressed')!=='true')
      throw Error('原筛选未恢复')
    await button('提醒与偏好').click()
    await page.locator('.alert-item.done').getByText('已读').waitFor()
    await button('提醒设置').click()
    await page.getByLabel('余量不高于').selectOption('20')
    await page.locator('.alert-item.low').click()
    await page.locator('.meter-value strong.warning',{hasText:'14%'}).first().waitFor()
    await page.getByText('已达 20% 提醒线').first().waitFor()
    return '18 条任务中定位、已读、恢复原筛选与滚动、20% 额度提醒'
  } finally{
    await page.unroute('**/sessions/*')
    await page.unroute('**/history?*')
  }
}
