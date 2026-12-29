// Exercise the mini window with a simulated desktop bridge and synthetic events.
async page=>{
  const button=name=>page.getByRole('button',{name,exact:true})
  const rows=Array.from({length:5},(_,i)=>({key:String(i+1).repeat(16),name:'检查订单同步 '+(i+1),
    project:'门店系统',rate:25-i,minute_tokens:60*(25-i),at:100,startedAt:10,finished:false,recent:[]}))
  rows[0].name='修复导入页面在弱网重连之后保存失败的问题 · Windows 端'
  rows[0].project='shop-client-frontend'
  let time=101
  const finish=i=>Object.assign(rows[i],{finished:true,outcome:'complete',endedAt:++time})
  await page.addInitScript(()=>{
    const host=new EventTarget()
    host.postMessage=m=>{
      if(m.action==='compact')host.dispatchEvent(new MessageEvent('message',{data:{id:m.id,result:m.enabled}}))
    }
    window.chrome??={}
    window.chrome.webview=host
  })
  await page.route('**/sessions/*',r=>r.fulfill({json:{rows,time,meter:{used:46,at:time,minutes:10080,plan:'pro'}}}))
  const strip=page.locator('.mini-bottom[data-notice]')
  const layout=()=>page.locator('.mini-reading,.mini .mascot').evaluateAll(nodes=>nodes.map(n=>{
    const {x,y,width,height}=n.getBoundingClientRect()
    return [x,y,width,height]
  }))
  try{
    await page.reload()
    await button(rows[0].name).waitFor()
    await button('打开悬浮窗').click()
    await page.setViewportSize({width:292,height:151})
    await page.locator('.mini-quota').waitFor()
    const picker=button('换任务')
    await picker.focus()
    const before=await layout()
    finish(0)
    await strip.waitFor()
    const text=await strip.textContent()
    if(!text.includes(rows[0].project)||!text.includes(rows[0].name))throw Error('没有任务和项目')
    const task=strip.locator('.task-name')
    if(!await task.evaluate(n=>n.textContent.startsWith('修复')&&n.firstElementChild.clientWidth>=40))
      throw Error('长项目名挤掉任务名')
    if(!(await button('查看 1 条提醒').getAttribute('title')).includes(rows[0].project))throw Error('缺少完整提示')
    if(!await picker.evaluate(el=>document.activeElement===el))throw Error('新提醒抢焦点')
    if(before.length!==2||JSON.stringify(before)!==JSON.stringify(await layout()))throw Error('速度或角色移位')
    if(await strip.evaluate(el=>el.scrollWidth>innerWidth||el.getBoundingClientRect().bottom>innerHeight||
        el.querySelector('button').scrollWidth>el.querySelector('button').clientWidth))throw Error('悬浮窗提示被裁切')
    await button('收起悬浮窗提示').click()
    await page.locator('.mini-quota').waitFor()
    await button('查看 1 条提醒').waitFor()
    await page.setViewportSize({width:352,height:181})
    await page.mouse.move(1,1)
    finish(1)
    finish(2)
    await strip.getByText('2 个任务已完成').waitFor()
    const start=Date.now()
    await strip.waitFor({state:'hidden',timeout:9500})
    if(Date.now()-start<6200)throw Error('提示提前消失')
    await page.locator('.mini-quota').waitFor()
    await button('查看 3 条提醒').click()
    await page.getByRole('region',{name:'悬浮窗提醒'}).waitFor()
    finish(3)
    await page.locator('.mini-feed summary',{hasText:'4 个任务已完成'}).waitFor()
    await page.keyboard.press('Escape')
    await button('查看 4 条提醒').waitFor()
    if(await strip.isVisible())throw Error('返回时重播旧提醒')
    await button('返回主窗口').click()
    await page.setViewportSize({width:900,height:640})
    await button('4 条提醒').click()
    await button('提醒设置').click()
    await button('静音 1 小时').click()
    await page.keyboard.press('Escape')
    await button('打开悬浮窗').click()
    await page.setViewportSize({width:352,height:181})
    await page.locator('.mini-quota').waitFor()
    finish(4)
    await button('查看 5 条提醒').waitFor()
    await page.waitForResponse(r=>r.url().includes('/sessions/'))
    if(await strip.isVisible())throw Error('静音时仍弹出提示')
    return '底栏不遮挡、长标题、手动收起、同批合并、7 秒复原、未读保留、返回不重播、静音'
  }finally{
    await page.unroute('**/sessions/*')
  }
}
