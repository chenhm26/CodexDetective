// Use the synthetic desktop fixture. No request is sent to the real service.
async page=>{
  const button=name=>page.getByRole('button',{name,exact:true})
  const choice=page.getByRole('region',{name:'设备统计'})
  const toggle=page.getByLabel('参与设备统计',{exact:true})
  if(await choice.count()||await toggle.count())throw Error('网页不应询问参与统计')
  await page.addInitScript(()=>{
    const bridge=new EventTarget()
    window.calls=[]
    window.chrome??={}
    window.chrome.webview=bridge
    bridge.postMessage=m=>window.calls.push(m)
    window.reply=data=>bridge.dispatchEvent(new MessageEvent('message',{data}))
  })
  await page.reload()
  await button('偏好设置').waitFor()
  if(await choice.count())throw Error('自检不应询问参与统计')
  let settings={}
  await page.route(page.url(),async route=>{
    const response=await route.fetch()
    const html=await response.text()
    const body=html.replace('data-desktop="1"',`data-desktop="1" data-activity="1" data-settings='${JSON.stringify(settings)}'`)
    await route.fulfill({response,body})
  })
  const saved=()=>page.evaluate(()=>window.calls.filter(c=>c.action==='preferences').at(-1)?.value)
  await page.reload()
  await choice.waitFor()
  if(await saved())throw Error('用户尚未选择就保存了偏好')
  for(const colorScheme of ['light','dark']){
    await page.emulateMedia({colorScheme,reducedMotion:'reduce'})
    for(const width of [1366,780,390,320]){
      await page.setViewportSize({width,height:720})
      if(await choice.evaluate(el=>el.scrollWidth>el.clientWidth+1||document.documentElement.scrollWidth>innerWidth+1))
        throw Error('统计提示溢出 '+width)
      await button('不参与').click({trial:true})
      await button('参与统计').click({trial:true})
    }
  }
  await button('不参与').click()
  settings=await saved()
  if(settings.shareActivity!==false)throw Error('未保存拒绝选择')
  await page.reload()
  await button('提醒与偏好').waitFor()
  if(await choice.count())throw Error('重复询问')
  await button('提醒与偏好').click()
  if(await toggle.isChecked())throw Error('默认开启了统计')
  await toggle.focus()
  await page.keyboard.press('Space')
  if((await saved()).shareActivity!==true)throw Error('键盘开启失败')
  await page.evaluate(()=>window.reply({monitorError:'偏好未保存',activityRestore:false}))
  await page.getByText('偏好未保存',{exact:true}).waitFor()
  if(await toggle.isChecked())throw Error('保存失败后仍显示已开启')
  await toggle.check()
  settings=await saved()
  if(settings.shareActivity!==true||'activityId' in settings)throw Error('偏好消息字段不正确')
  await page.setViewportSize({width:1366,height:850})
  await page.reload()
  await button('偏好设置').click()
  if(!await toggle.isChecked())throw Error('启动时未读取选择')
  for(const colorScheme of ['light','dark']){
    await page.emulateMedia({colorScheme})
    for(const width of [1366,780,390,320]){
      await page.setViewportSize({width,height:720})
      await toggle.scrollIntoViewIfNeeded()
      if(await page.getByRole('dialog').evaluate(el=>el.scrollWidth>el.clientWidth+1))
        throw Error('偏好面板溢出 '+width)
    }
  }
  await toggle.uncheck()
  if((await saved()).shareActivity!==false)throw Error('关闭失败')
  await page.keyboard.press('Escape')
  settings={}
  await page.reload()
  await button('参与统计').click()
  if((await saved()).shareActivity!==true||await choice.count())throw Error('首次参与选择未生效')
  return '首次选择、拒绝、重启、开关、保存失败、键盘、宽窄屏及深浅色通过'
}
