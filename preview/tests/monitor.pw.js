// Synthetic fixtures only. No system notification, capture, file or clipboard operation.
async page=>{
  const button=name=>page.getByRole('button',{name,exact:true})
  const click=async name=>button(name).click()
  const sessions='**/sessions/*'
  await page.addInitScript(()=>{
    const host=new EventTarget()
    window.calls=[]
    host.postMessage=m=>{
      window.calls.push(m)
      if(m.action==='compact') host.dispatchEvent(new MessageEvent('message',{data:{id:m.id,result:m.enabled}}))
    }
    window.chrome??={}
    window.chrome.webview=host
  })
  const now=await page.evaluate(()=>Math.floor(Date.now()/1000))
  const row={key:'a'.repeat(16),name:'任务甲',project:'小飞机',rate:10,at:now-2,startedAt:now-60,
    minute_tokens:600,total:800,model:'demo',requested:'demo',reported:'未采集',status:'未采集',finished:false,recent:[]}
  const rows=[row,{...row,key:'b'.repeat(16),name:'任务乙',project:'演示',rate:6,minute_tokens:360},
    {...row,key:'c'.repeat(16),name:'远端',project:'远程项目',origin:'remote-control',device:'远程 A',rate:8,minute_tokens:480}]
  let time=now
  const meter={minutes:300,at:time,used:92,plan:'pro',identified:true}
  await page.route(sessions,r=>r.fulfill({json:{rows,time,meter,alerts:[{model:'demo',length:'1–255',effort:'high'}]}}))
  try {
    await page.reload()
    await button('2 条提醒').waitFor()
    await click('收藏 任务乙')
    await click('只看收藏')
    await page.locator('.sessions .session-name').getByText('演示').waitFor()
    if(await page.locator('.sessions tbody tr').count()!==1)throw Error('收藏筛选')
    await click('只看收藏')
    const search=page.getByRole('searchbox')
    await search.fill('飞机')
    await page.waitForFunction(()=>document.querySelector('.dial b')?.textContent==='10.0')
    await search.fill('')
    await click('任务甲')
    await click('跟随选中')
    await page.keyboard.press('Control+f')
    if(!await search.evaluate(el=>el===document.activeElement))throw Error('找不到搜索焦点')
    await search.fill('远程 项目')
    await page.getByLabel('按设备筛选').selectOption('remote')
    if(await page.locator('.sessions tbody tr').count()!==1)throw Error('跨字段筛选')
    if(await page.locator('.current h2').textContent()!=='任务甲')throw Error('筛选更换了跟随目标')
    await click('显示跟随会话')
    if(!await button('任务甲').evaluate(el=>el===document.activeElement))throw Error('未定位到跟随会话')
    await page.getByLabel('按设备筛选').selectOption('remote')
    await search.fill('远程 项目')
    await search.press('ArrowDown')
    if(!await button('远程 A 远端').evaluate(el=>el===document.activeElement))throw Error('方向键定位失败')
    await page.keyboard.press('Enter')
    if(await page.locator('.dial b').textContent()!=='8.0')throw Error('键盘切换任务失败')
    await search.press('Escape')
    if(await search.inputValue()!==''||await page.getByLabel('按设备筛选').inputValue()!=='remote')
      throw Error('清除搜索应保留设备范围')
    await page.getByLabel('按设备筛选').selectOption('local')
    await search.press('ArrowDown')
    await page.keyboard.press('ArrowDown')
    if(!await button('任务甲').evaluate(el=>el===document.activeElement))throw Error('收藏行之后的键盘定位失败')
    await page.keyboard.press('ArrowUp')
    await page.keyboard.press('Enter')
    if(await page.locator('.dial b').textContent()!=='6.0')throw Error('收藏行键盘定位失败')
    await page.getByLabel('按设备筛选').selectOption('')
    await click('全部会话')
    await click('远程 A 远端')
    await click('请求明细')
    await click('留在实时监控')
    await click('任务甲')
    await click('异常记录')
    const select=page.getByLabel('选择会话')
    if(await select.inputValue()!=='')throw Error('异常默认范围不是本机全部')
    await click('2 条提醒')
    await click('提醒设置')
    await page.getByLabel('Windows 通知').check()
    await click('静音 1 小时')
    await page.getByRole('button',{name:/取消静音/}).click()
    await page.keyboard.press('Escape')
    time+=2
    Object.assign(row,{finished:true,outcome:'complete',endedAt:time})
    Object.assign(meter,{used:2,at:time})
    await button('3 条提醒').waitFor()
    await click('3 条提醒')
    await page.locator('.alert-item.done').click()
    await button('近 24 小时').waitFor()
    await page.waitForFunction(()=>document.querySelector('.current h2')?.textContent==='任务甲')
    await page.waitForResponse(r=>r.url().includes('/sessions/'))
    const calls=await page.evaluate(()=>window.calls)
    if(calls.some(m=>!['preferences','notice'].includes(m.action))||
       JSON.stringify(calls).includes('任务')||calls.filter(m=>m.action==='notice').length!==1||
       calls.at(-1).kind!=='many')throw Error('通知未合并或发送了无关数据')
    await page.setViewportSize({width:900,height:640})
    await click('任务乙')
    await page.getByRole('dialog',{name:'会话状态'}).waitFor()
    await page.keyboard.press('Escape')
    return '搜索、收藏、远程范围确认、全局异常、静音、恢复、完成、合并通知与紧凑详情'
  } finally {
    await page.unroute(sessions)
  }
}
