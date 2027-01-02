// The same desktop feed drives the main window and each compact layout.
async page=>{
  const assert=(ok,reason)=>{if(!ok)throw Error(reason)}
  const button=name=>page.getByRole('button',{name,exact:true})
  await page.emulateMedia({reducedMotion:'no-preference',colorScheme:'light'})
  await page.addInitScript(()=>{
    const bridge=new EventTarget()
    window.reply=data=>bridge.dispatchEvent(new MessageEvent('message',{data}))
    bridge.postMessage=msg=>{
      if(msg.action==='compact') window.reply({id:msg.id,result:msg.enabled})
      if(msg.action==='window.outline'&&msg.mask) window.reply({miniOutline:msg.id})
    }
    window.chrome??={}
    window.chrome.webview=bridge
  })
  let time=600,confirmed=590,used=94
  await page.route('**/sessions/*',r=>{
    const meter={plan:'pro',identified:true,minutes:10080,used,weekConfirmedAt:confirmed,at:++time}
    return r.fulfill({json:{time,rows:[{key:'a'.repeat(16),name:'模拟周窗口',startedAt:500,rate:97.4,
      at:time,minute_tokens:5844,recent:[]}],meter,meters:[meter]}})
  })
  const sun=page.locator('.week-sun')
  const show=async()=>{
    confirmed=time+1
    used=4
    await sun.getByText('周额度已重置',{exact:true}).waitFor({timeout:3500})
    assert(await sun.count()===1,'同一窗口出现多份日出')
  }
  const end=async()=>sun.waitFor({state:'detached',timeout:5500})
  const bounds=sel=>page.locator(sel).evaluate(el=>{
    const {x,y,width,height}=el.getBoundingClientRect()
    return [x,y,width,height].join('/')
  })
  await page.reload()
  await button('模拟周窗口').waitFor()
  assert(!await sun.count(),'启动补播旧周期')
  const focus=button('打开悬浮窗')
  await focus.focus()
  await show()
  assert(await focus.evaluate(el=>el===document.activeElement),'动画抢焦点')
  assert(!await page.locator('.alert-banner').count(),'周恢复出现重复横幅')
  assert(await sun.locator('img').evaluateAll(images=>images.length>=2&&images.every(i=>i.naturalWidth>0)),'太阳或云未载入')
  assert(await sun.evaluate(el=>el.getAnimations({subtree:true}).some(a=>a.animationName==='week-rise')),'未播放日出')
  const stamp=await sun.getAttribute('data-week')
  await page.setViewportSize({width:320,height:710})
  const cue=await sun.boundingBox()
  const actions=await page.locator('.header-actions').boundingBox()
  assert(cue.y>=actions.y+actions.height||cue.y+cue.height<=actions.y,'重置提示盖住了第二行按钮')
  await focus.click()
  await page.setViewportSize({width:352,height:181})
  await page.locator('.mini-dial .week-sun').waitFor()
  assert(await sun.getAttribute('data-week')===stamp,'切换窗口重播')
  await end()
  const digits=await bounds('.mini-number')
  await show()
  assert(await bounds('.mini-number')===digits,'仪表盘数字位移')
  await button('换任务').click()
  await page.locator('.mini-inbox').waitFor()
  assert(await sun.isVisible(),'任务列表没有提示')
  await page.keyboard.press('Escape')
  await end()
  await page.evaluate(()=>window.reply({miniSettings:{miniSize:'small',miniPinned:true,miniTransparency:0}}))
  await page.setViewportSize({width:184,height:216})
  await page.locator('.lens-value').waitFor()
  const value=await bounds('.lens-value')
  await show()
  await page.locator('.lens-readout').hover()
  assert(await bounds('.lens-value')===value,'放大镜速度位移')
  assert(await page.locator('.lens-caption').evaluate(el=>getComputedStyle(el).opacity==='0'),'标题与日出重叠')
  await page.locator('.lens-bell').click()
  await page.locator('section[aria-label="悬浮窗提醒"]').waitFor()
  assert(await sun.isVisible(),'提醒列表没有提示')
  await page.keyboard.press('Escape')
  await end()
  await page.emulateMedia({reducedMotion:'reduce',colorScheme:'dark'})
  await show()
  assert(!await sun.evaluate(el=>el.getAnimations({subtree:true}).length),'减少动态效果仍在播放')
  await end()
  await page.locator('.lens-info').getByText('周余 96%').waitFor()
  await page.waitForTimeout(1300)
  assert(!await sun.count(),'轮询时重播')
  return '主窗、仪表盘、放大镜、任务和提醒列表、减少动态效果通过'
}
