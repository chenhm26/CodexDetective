// The desktop host is simulated. No notifications or real window operations.
async page=>{
  const button=name=>page.getByRole('button',{name,exact:true})
  const first={key:'1'.repeat(16),name:'处理导出任务 · Windows 端',rate:57.5,minute_tokens:3450,finished:false,
    startedAt:90,at:99,recent:[]}
  const second={...first,key:'2'.repeat(16),name:'本机测试',rate:3.1,minute_tokens:186}
  const rows=[first,second]
  let time=100
  await page.addInitScript(()=>{
    const host=new EventTarget()
    host.postMessage=m=>{
      if(m.action==='compact')host.dispatchEvent(new MessageEvent('message',{data:{id:m.id,result:m.enabled}}))
    }
    window.chrome??={}
    window.chrome.webview=host
  })
  await page.route('**/sessions/*',r=>r.fulfill({json:{rows,time,meter:{used:46,at:time,minutes:10080,plan:'pro'}}}))
  try{
    await page.reload()
    await button(first.name).waitFor()
    await button('打开悬浮窗').click()
    await page.setViewportSize({width:292,height:151})
    // The overview shows the active count and describes the measured count on the speed button.
    await button('查看活动会话').getByText('2',{exact:true}).waitFor()
    const source=await button('换任务').getAttribute('aria-description')
    if(!source?.endsWith('2 个可测'))throw Error('悬浮窗未标明可测会话数 '+source)
    await page.getByRole('button',{name:/切换到单条/}).click()
    await page.locator('.mini .spoken-speed',{hasText:'57.5'}).waitFor()
    Object.assign(first,{finished:true,outcome:'complete',endedAt:++time})
    const bell=button('查看 1 条提醒')
    await bell.waitFor()
    await button('查看活动会话').getByText('1',{exact:true}).waitFor()
    if(await page.locator('.mini').evaluate(el=>el.scrollHeight>innerHeight||el.scrollWidth>innerWidth))
      throw Error('最小尺寸溢出')
    await bell.click()
    await page.getByRole('button',{name:/任务完成.*Windows/}).waitFor()
    await page.keyboard.press('Escape')
    if(!await bell.evaluate(el=>document.activeElement===el))throw Error('返回悬浮窗后键盘失焦')
    await bell.press('Enter')
    await page.getByRole('button',{name:/任务完成.*Windows/}).click()
    await page.setViewportSize({width:900,height:640})
    await page.waitForFunction(name=>document.activeElement?.getAttribute('aria-label')===name,first.name)
    await button('提醒与偏好').waitFor()
    return '最小悬浮窗、读数切换、完成提醒、键盘返回与定位已完成任务'
  }finally{
    await page.unroute('**/sessions/*')
  }
}
