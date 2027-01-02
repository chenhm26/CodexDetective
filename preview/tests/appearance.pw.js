// Exercise the Rust desktop bridge with an offline settings file and no server account.
async page=>{
  const saved={appearance:'light',pins:['abcde01234567890'],density:'dense',low:15,stall:10,
    muteUntil:0,disabled:['account'],system:false,shareActivity:false,autoCheck:false}
  await page.route(page.url(),async route=>{
    const response=await route.fetch()
    const settings=JSON.stringify(saved).replaceAll('"','&quot;')
    const body=(await response.text()).replace('<div id="root"',`<div id="root" data-runtime="rust" data-settings="${settings}"`)
    await route.fulfill({response,body})
  })
  await page.addInitScript(()=>{
    localStorage.setItem('detective.appearance','dark')
    window.sent=[]
    window.detectiveHost={postMessage(request){
      if(request.action==='local.read'){
        const result={time:Date.now()/1000,rows:[],skipped:0,meters:[],alerts:[],capturing:false}
        queueMicrotask(()=>window.dispatchEvent(new MessageEvent('codex-data',{data:{id:request.id,result}})))
      }
      if(request.action!=='preferences')return
      if(window.disconnected)throw Error('Offline desktop')
      window.sent.push(request.value)
    }}
  })
  const button=name=>page.getByRole('button',{name,exact:true})
  async function selected(name,dark){
    if(await button(name).getAttribute('aria-pressed')!=='true'||
      await page.locator('html').evaluate(el=>el.classList.contains('dark'))!==dark)
      throw Error('外观按钮或窗口配色不符 '+name)
  }
  await page.emulateMedia({colorScheme:'dark',reducedMotion:'reduce'})
  await page.reload()
  await button('偏好设置').click()
  await selected('浅色',false)
  await button('深色').click()
  await page.evaluate(()=>window.dispatchEvent(new MessageEvent('codex-detective',
    {data:{monitorError:'偏好未保存',appearanceRestore:'light'}})))
  await page.getByText('偏好未保存',{exact:true}).waitFor()
  await selected('浅色',false)
  await button('深色').click()
  await selected('深色',true)
  await page.evaluate(()=>{window.disconnected=true})
  await button('浅色').click()
  await selected('深色',true)
  await page.evaluate(()=>{window.disconnected=false})
  await button('跟随系统').click()
  await selected('跟随系统',true)
  await page.emulateMedia({colorScheme:'light',reducedMotion:'reduce'})
  await page.waitForFunction(()=>!document.documentElement.classList.contains('dark'))
  const sent=await page.evaluate(()=>window.sent)
  if(sent.map(v=>v.appearance).join()!=='dark,dark,auto'||sent.some(v=>
    v.pins[0]!==saved.pins[0]||v.low!==saved.low||v.density!==saved.density||v.autoCheck!==false))
    throw Error('重试未提交或其他偏好丢失')
  await page.keyboard.press('Escape')
  await page.getByRole('dialog',{name:'提醒与偏好'}).waitFor({state:'detached'})
  await page.evaluate(()=>window.dispatchEvent(new MessageEvent('codex-detective',
    {data:{monitorError:'偏好未保存',appearanceRestore:'dark'}})))
  await page.waitForFunction(()=>document.documentElement.classList.contains('dark'))
  await button('偏好设置').click()
  await selected('深色',true)
  await button('浅色').focus()
  await page.keyboard.press('Enter')
  await selected('浅色',false)
  if(await page.evaluate(()=>window.sent.at(-1).appearance)!=='light')throw Error('键盘重试未保存')
  return '桌面偏好优先，保存失败和断开时恢复，重试、跟随系统与其他设置通过'
}
