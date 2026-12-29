// Synthetic feed only, including simultaneous completions and a backlog of stalled sessions.
async page=>{
  const button=name=>page.getByRole('button',{name,exact:true})
  let time=1200
  const rows=Array.from({length:21},(_,i)=>({key:String(i+1).padStart(16,'0'),name:'任务 '+(i+1),
    rate:25-i,at:i<3?1199:900-i*60,startedAt:1,finished:false,recent:[]}))
  const finish=row=>Object.assign(row,{finished:true,outcome:'complete',endedAt:time})
  await page.route('**/sessions/*',r=>r.fulfill({json:{time,rows}}))
  const banner=page.getByRole('region',{name:'新提醒'})
  try{
    await page.setViewportSize({width:900,height:640})
    await page.reload()
    await button('18 条提醒').waitFor()
    if(await banner.count())throw Error('首屏回放旧提醒')
    await button('18 条提醒').click()
    const group=page.locator('summary').filter({hasText:'长时间无输出'})
    await group.click()
    if(!await page.locator('.alert-item.stall').first().innerText().then(t=>t.includes('任务 21')))throw Error('没有优先展示等待最久的任务')
    await page.keyboard.press('Escape')
    await page.getByRole('searchbox').fill('任务 4')
    time++
    rows.slice(0,3).forEach(finish)
    await banner.getByText('3 个任务已完成').waitFor()
    if(!await page.getByRole('searchbox').evaluate(el=>el===document.activeElement))throw Error('新消息抢走焦点')
    await banner.getByRole('button',{name:/查看提醒/}).click()
    await button('全部已读').click()
    if(await page.locator('.alert-item.done').count()!==3)throw Error('批量已读后丢失记录')
    await button('提醒设置').click()
    await page.getByLabel('窗口内横幅').uncheck()
    await page.keyboard.press('Escape')
    await button('18 条提醒').waitFor()
    time++
    finish(rows[3])
    await page.waitForResponse(r=>r.url().includes('/sessions/'))
    await page.locator('.alert-button').click()
    await page.getByText('1 条未读').waitFor()
    await page.keyboard.press('Escape')
    await page.reload()
    await button('17 条提醒').click()
    await button('提醒设置').click()
    if(await page.getByLabel('窗口内横幅').isChecked())throw Error('未保存窗口内横幅偏好')
    return '旧提醒静默、等待时长分组、三条合并、键盘焦点、全部已读、偏好持久化'
  }finally{
    await page.unroute('**/sessions/*')
  }
}
