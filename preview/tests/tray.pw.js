// The real WinForms close and menu paths are exercised separately in test_window_tray.py.
async page=>{
  const url=page.url()
  const button=name=>page.getByRole('button',{name,exact:true})
  const dialog=page.getByRole('dialog',{name:'关闭主窗口',exact:true})
  const remember=dialog.getByLabel('记住我的选择',{exact:true})
  const select=page.getByRole('combobox',{name:'关闭主窗口时'})
  const close=button('关闭窗口')
  const reply=data=>page.evaluate(value=>window.reply(value),data)
  const last=()=>page.evaluate(()=>window.calls.at(-1))
  const check=(ok,message)=>{if(!ok)throw Error(message)}
  await button('偏好设置').click()
  check(!await select.count(),'网页不应显示 Windows 托盘选项')
  await page.keyboard.press('Escape')
  await page.route(url,async route=>{
    const response=await route.fetch()
    const body=(await response.text()).replace('data-desktop="1"','data-desktop="1" data-frame="1"')
    await route.fulfill({response,body})
  })
  await page.addInitScript(()=>{
    const host=new EventTarget()
    window.calls=[]
    window.reply=data=>host.dispatchEvent(new MessageEvent('message',{data}))
    host.postMessage=m=>{
      window.calls.push(m)
      if(m.action==='window.close')window.reply({closePrompt:true})
      if(m.action==='window.choose'){
        if(window.failSave&&m.value)return window.reply({closeError:'无法保存选择。'})
        window.reply({closePrompt:false,closeAction:m.value?.closeAction??'ask'})
        if(m.choice==='tray')window.reply({windowCompact:true})
      }
    }
    window.chrome??={}
    window.chrome.webview=host
  })
  try{
    await page.reload()
    await close.click()
    await dialog.waitFor()
    check(!await remember.isChecked(),'默认不保存选择')
    check(await button('最小化到托盘').evaluate(el=>el===document.activeElement),'默认操作应为托盘')
    for(const colorScheme of ['light','dark']){
      await page.emulateMedia({colorScheme,reducedMotion:'reduce'})
      for(const width of [1366,780,390,320]){
        await page.setViewportSize({width,height:620})
        check(await dialog.evaluate(d=>d.scrollWidth<=d.clientWidth+1&&d.scrollHeight<=d.clientHeight+1&&
          [...d.querySelectorAll('button')].every(b=>{
            const r=b.getBoundingClientRect()
            return b.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2))
          })),'关闭提示溢出或遮挡 '+width+' '+colorScheme)
      }
    }
    await page.setViewportSize({width:1366,height:820})
    await remember.check()
    await page.keyboard.press('Escape')
    await dialog.waitFor({state:'detached'})
    check((await last()).choice==='cancel'&&(await last()).value===null,'取消不应保存')
    check(await close.evaluate(el=>el===document.activeElement),'取消后焦点未回到关闭按钮')
    await close.click()
    await dialog.waitFor()
    await page.keyboard.press('Enter')
    await page.locator('.mini').waitFor()
    check((await close.getAttribute('title')).includes('托盘'),'小窗应说明收起后仍在监控')
    check((await last()).choice==='tray'&&(await last()).value===null,'未勾选时只执行一次')
    await reply({windowCompact:false})
    await close.click()
    await remember.check()
    await page.evaluate(()=>{window.failSave=true})
    await button('直接退出').click()
    await dialog.getByRole('alert').waitFor()
    check((await last()).value.closeAction==='exit','退出选择未传递')
    await page.evaluate(()=>{window.failSave=false})
    await button('最小化到托盘').click()
    await page.locator('.mini').waitFor()
    check((await last()).value.closeAction==='tray','托盘选择未保存')
    await reply({windowCompact:false})
    await button('偏好设置').click()
    check(await select.inputValue()==='tray','偏好设置没有同步关闭选择')
    await select.selectOption('exit')
    check((await last()).value.closeAction==='exit','偏好设置未保存退出')
    await reply({monitorError:'偏好未保存',closeAction:'tray'})
    await page.getByText('偏好未保存',{exact:true}).waitFor()
    check(await select.inputValue()==='tray','保存失败时应恢复原值')
    await select.selectOption('ask')
    check((await last()).value.closeAction==='ask','无法恢复每次询问')
    await page.keyboard.press('Escape')
    await reply({closePrompt:true})
    await button('直接退出').click()
    check((await last()).choice==='exit'&&(await last()).value===null,'直接退出不应强制记住')
    return '首次关闭、键盘默认项、取消、只用一次、保存失败重试、托盘还原、修改偏好与四档宽度深浅色'
  }finally{
    await page.unroute(url)
  }
}
