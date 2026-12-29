// The real WinForms close and menu paths are exercised separately in test_window_tray.py.
async page=>{
  const url=page.url()
  const button=name=>page.getByRole('button',{name,exact:true})
  const dialog=page.getByRole('dialog',{name:'关闭主窗口',exact:true})
  const remember=dialog.getByLabel('记住我的选择',{exact:true})
  const select=page.getByRole('combobox',{name:'关闭主窗口时'})
  const transparency=page.getByRole('slider',{name:'悬浮窗透明度'})
  const pin=button('悬浮窗始终置顶')
  const pinSetting=page.getByRole('checkbox',{name:'悬浮窗始终置顶'})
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
    check((await button('关闭悬浮窗').getAttribute('title')).includes('托盘'),'悬浮窗应说明收起后仍在监控')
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
    check(await pin.getAttribute('aria-pressed')==='true','旧偏好应默认置顶')
    await pin.press('Space')
    check((await last()).action==='preferences'&&(await last()).value.miniPinned===false,
      '悬浮窗图钉不应更改主窗口置顶')
    check(await pin.getAttribute('aria-pressed')==='false','图钉没有取消置顶')
    await reply({monitorError:'悬浮窗设置未保存',miniSettings:{miniSize:'standard',miniTransparency:0,miniPinned:true}})
    await page.getByText('查看错误',{exact:true}).click()
    await page.getByText('悬浮窗设置未保存',{exact:true}).waitFor()
    await page.keyboard.press('Escape')
    check(await pin.getAttribute('aria-pressed')==='true','保存失败未还原图钉')
    await reply({miniSettings:{miniSize:'standard',miniTransparency:0,miniPinned:false}})
    await page.locator('.mini-pin[aria-pressed=false]').waitFor()
    await pin.click()
    check((await last()).value.miniPinned===true,'无法从悬浮窗重新置顶')
    await reply({windowCompact:false})
    await button('偏好设置').click()
    check(await select.inputValue()==='tray','偏好设置没有同步关闭选择')
    for(const colorScheme of ['light','dark']){
      await page.emulateMedia({colorScheme,reducedMotion:'reduce'})
      const switches=await page.locator('.switch-row .toggle').evaluateAll(nodes=>nodes.map(el=>{
        const track=el.getBoundingClientRect()
        const knob=el.querySelector('.toggle-icon').getBoundingClientRect()
        const active=el.querySelector('input').checked
        const gap=active?track.right-knob.right:knob.left-track.left
        return {active,ok:Math.abs(knob.width-knob.height)<.1&&Math.abs(knob.top-track.top-2)<.5&&
          Math.abs(gap-2)<.5&&knob.bottom<track.bottom}
      }))
      check(switches.every(t=>t.ok)&&new Set(switches.map(t=>t.active)).size===2,
        colorScheme+' 偏好开关应使用居中圆形滑块，开关两端留白相同')
    }
    check(await button('仪表盘').getAttribute('aria-pressed')==='true'&&await transparency.inputValue()==='0',
      '原有偏好应使用不透明的仪表盘')
    await button('放大镜').click()
    await transparency.press('ArrowRight')
    check(await pinSetting.isChecked(),'置顶设置未同步')
    await pinSetting.press('Space')
    check(await pinSetting.evaluate(el=>document.activeElement===el),'切换置顶后丢失键盘焦点')
    const prefs=(await last()).value
    check(prefs.miniSize==='small'&&prefs.miniTransparency===10&&prefs.closeAction==='tray'&&prefs.miniPinned===false,
      '悬浮窗设置没有一并保存')
    await reply({monitorError:'保存失败',miniSettings:{miniSize:'standard',miniTransparency:0,miniPinned:true}})
    await page.getByText('保存失败',{exact:true}).waitFor()
    check(await button('仪表盘').getAttribute('aria-pressed')==='true'&&await transparency.inputValue()==='0',
      '写入失败没有恢复悬浮窗设置')
    check(await pinSetting.isChecked(),'保存失败后置顶开关未还原')
    const sent=await page.evaluate(()=>window.calls.length)
    await reply({miniSettings:{miniSize:'small',miniTransparency:40,miniPinned:false}})
    await page.locator('[aria-label="悬浮窗样式"] .button-active',{hasText:'放大镜'}).waitFor()
    check(await transparency.inputValue()==='40','没有同步托盘设置')
    check(!await pinSetting.isChecked(),'托盘取消置顶后开关未同步')
    check(await page.evaluate(()=>window.calls.length)===sent,'收到托盘设置时不应再次保存')
    await select.selectOption('exit')
    check((await last()).value.closeAction==='exit','偏好设置未保存退出')
    check((await last()).value.miniSize==='small'&&(await last()).value.miniTransparency===40&&(await last()).value.miniPinned===false,
      '保存其他设置时覆盖了托盘选项')
    await reply({monitorError:'偏好未保存',closeAction:'tray'})
    await page.getByText('偏好未保存',{exact:true}).waitFor()
    check(await select.inputValue()==='tray','保存失败时应恢复原值')
    await select.selectOption('ask')
    check((await last()).value.closeAction==='ask','无法恢复每次询问')
    await page.keyboard.press('Escape')
    await reply({closePrompt:true})
    await button('直接退出').click()
    check((await last()).choice==='exit'&&(await last()).value===null,'直接退出不应强制记住')
    return '关闭与托盘还原、悬浮窗样式与透明度、图钉与偏好和托盘同步、保存失败回退'
  }finally{
    await page.unroute(url)
  }
}
