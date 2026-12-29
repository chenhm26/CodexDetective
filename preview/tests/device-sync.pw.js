// Desktop bridge fixture. Never send a real code or perform a network exchange.
async page=>{
  const button=name=>page.getByRole('button',{name,exact:true})
  const toggle=page.getByLabel('多设备同步',{exact:true})
  await page.addInitScript(()=>{
    const bridge=new EventTarget()
    window.chrome??={}
    window.chrome.webview=bridge
    window.ops=[]
    bridge.postMessage=m=>{
      if(m.action!=='sync.control') return
      window.ops.push(m.op)
      const enabled=m.op!=='off'
      const deviceSync={enabled,state:enabled?'ok':'off',checked:Date.now()/1000}
      if(m.op==='create'||m.op==='show') deviceSync.code='a'.repeat(40)
      bridge.dispatchEvent(new MessageEvent('message',{data:{deviceSync}}))
    }
  })
  await page.route(page.url(),async route=>{
    const response=await route.fetch()
    const body=(await response.text()).replace('data-desktop="1"','data-desktop="1" data-sync="1"')
    await route.fulfill({response,body})
  })
  await page.reload()
  await button('偏好设置').click()
  if(await toggle.isChecked()||await page.evaluate(()=>window.ops.length)) throw Error('默认开启')
  await toggle.focus()
  await page.keyboard.press('Space')
  await button('创建同步组').waitFor()
  if(await page.evaluate(()=>window.ops.length)) throw Error('未确认就配对')
  await button('创建同步组').click()
  const secret=page.getByLabel('本组配对码',{exact:true})
  await secret.waitFor()
  if((await secret.inputValue()).length!==40) throw Error('配对码未显示')
  for(const colorScheme of ['light','dark']){
    await page.emulateMedia({colorScheme})
    for(const width of [1366,390,320]){
      await page.setViewportSize({width,height:750})
      await secret.scrollIntoViewIfNeeded()
      const dialog=page.getByRole('dialog')
      if(await dialog.evaluate(el=>el.scrollWidth>el.clientWidth+1)) throw Error('同步内容溢出')
      if(await secret.evaluate(el=>el.scrollWidth>el.clientWidth+1||el.scrollHeight>el.clientHeight+1))
        throw Error('配对码显示不完整')
      if(width!==390)await dialog.screenshot({path:'sync-'+colorScheme+width+'.png'})
    }
  }
  await button('隐藏配对码').click()
  await toggle.uncheck()
  await toggle.check()
  await page.getByLabel('其他设备的配对码',{exact:true}).fill('b'.repeat(40))
  await button('加入同步组').click()
  await button('显示配对码').waitFor()
  await toggle.uncheck()
  const ops=await page.evaluate(()=>window.ops.join(','))
  if(ops!=='create,off,join,off') throw Error(ops)
  if(await secret.count()) throw Error('关闭后残留配对码')
  await page.keyboard.press('Escape')
  await page.setViewportSize({width:1366,height:850})
  await page.route('**/sessions/**',async route=>{
    const response=await route.fetch()
    const json=await response.json()
    json.resets.deviceSync={enabled:true,state:'ok',checked:json.time,at:json.time-5,weekly:73,
      devices:2,batches:2,output:303}
    await route.fulfill({response,json})
  })
  await page.reload()
  await button('订阅额度').click()
  await page.getByText('同一时区的 2 台设备 · 今日 2 批 · 输出 303 Token').waitFor()
  await page.getByText(/其他设备的较新回报.*本周剩余 27%/).waitFor()
  for(const width of [1366,320]){
    await page.setViewportSize({width,height:800})
    if(await page.locator('.quota-hint').first().evaluate(el=>el.scrollWidth>el.clientWidth+1))
      throw Error('合计显示不完整')
  }
  return '默认关闭、手动配对、退出、按设备合计、最新额度和窄屏配对码通过'
}
