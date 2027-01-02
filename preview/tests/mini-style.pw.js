// Run against the desktop entry with synthetic sessions. Simulate only native messages.
async page=>{
  const check=(ok,message)=>{if(!ok)throw Error(message)}
  const button=name=>page.getByRole('button',{name,exact:true})
  const errors=[]
  page.on('pageerror',e=>errors.push(e.message))
  await page.addInitScript(()=>{
    const host=new EventTarget()
    window.calls=[]
    window.reply=data=>host.dispatchEvent(new MessageEvent('message',{data}))
    host.postMessage=m=>{
      window.calls.push(m)
      if(m.action==='compact')window.reply({id:m.id,result:m.enabled})
      if(m.action==='window.outline'&&m.mask)window.reply({miniOutline:m.id})
    }
    window.chrome??={}
    window.chrome.webview=host
  })
  let time=600,rate=97.4,confirmed=590,speed=1000
  await page.route('**/sessions/*',r=>{
    const meter={at:++time,identified:true,plan:'pro',used:confirmed>590?4:36,minutes:10080,weekConfirmedAt:confirmed}
    return r.fulfill({json:{time,peaks:{speed,sessions:1},meter,meters:[meter],rows:[{
      name:'测试云朵',key:'b'.repeat(16),startedAt:500,at:time,rate,minute_tokens:Math.round(rate*60),recent:[]}]}})
  })
  await page.emulateMedia({reducedMotion:'no-preference',colorScheme:'light'})
  await page.reload()
  await button('测试云朵').waitFor()
  await button('打开悬浮窗').click()
  await page.setViewportSize({width:352,height:181})
  const styles=button('切换风格')
  const panel=page.getByRole('region',{name:'悬浮窗风格'})
  const cloud=page.locator('.cloud-window[data-ready=true]')
  const mask=()=>page.evaluate(()=>window.calls.filter(m=>m.action==='window.outline').at(-1)?.mask)
  const prefs=()=>page.evaluate(()=>window.calls.filter(m=>m.action==='preferences').at(-1)?.value)
  const choose=async(name,size,width,height)=>{
    await page.locator('main.mini').hover()
    await styles.click({timeout:2500})
    await panel.waitFor()
    if(size==='tech'){
      const reset=await page.locator('.week-sun').boundingBox()
      const choices=await panel.locator('.style-options').boundingBox()
      check(reset&&reset.y+reset.height<=choices.y,'周重置提示盖住了风格选择')
    }
    await button(name).click()
    await page.setViewportSize({width,height})
    await panel.waitFor({state:'hidden'})
    check((await prefs()).miniSize===size,'风格未保存 '+name)
  }
  await choose('云朵','cloud',342,228)
  await cloud.waitFor({timeout:4000})
  await cloud.getByText('97.4',{exact:true}).waitFor()
  await cloud.getByText('周余 64%').waitFor()
  check((await mask())?.length===1280,'没有云朵点击轮廓')
  await cloud.locator('canvas[data-moving=false]').waitFor({timeout:3500})
  // Native drag areas may not send DOM pointer events. Start outside the window.
  await page.mouse.move(-10,-10)
  await page.waitForTimeout(300)
  const idle=await mask()
  const contains=(encoded,x,y)=>{
    const rows=atob(encoded),row=4*Math.floor(y*240)
    return [row,row+2].some(i=>rows.charCodeAt(i)<=x*240&&x*240<rows.charCodeAt(i+1))
  }
  check(!contains(idle,.895,.17),'隐藏的返回按钮仍拦截桌面')
  await page.evaluate(()=>window.reply({miniHover:true}))
  const expanded=await mask()
  check(await cloud.evaluate(el=>getComputedStyle(el.closest('.mini-stage')).backgroundColor!=='rgba(0, 0, 0, 0)'),
    'Windows 在全透明区域会把鼠标传给下层窗口')
  for(let i=0;i<=20;i++){
    const t=i/20
    check(contains(expanded,.55+.345*t,.55-.38*t),'从主读数移到返回按钮时断开 '+i)
    check(contains(expanded,.895+.055*t,.17+.28*t),'从返回移到关闭按钮时断开 '+i)
  }
  await page.evaluate(()=>window.reply({miniHover:false}))
  await page.waitForTimeout(50)
  check(await cloud.locator('.cloud-tools button').evaluateAll(nodes=>nodes.every(b=>getComputedStyle(b).pointerEvents!=='none')),
    '短暂移出时提前禁用了按钮')
  check(await mask()===expanded,'淡出中裁掉了按键')
  await page.waitForTimeout(250)
  check(await mask()===idle,'淡出后没有恢复原轮廓')
  for(const [width,height] of [[288,192],[342,228],[525,308],[300,310]]){
    await page.setViewportSize({width,height})
    await cloud.hover()
    for(const action of ['返回主窗口','切换风格','关闭悬浮窗','换任务','悬浮窗始终置顶','查看提醒与设置'])
      await button(action).click({trial:true,timeout:1800})
    const clear=await cloud.evaluate(el=>{
      const b=el.getBoundingClientRect()
      const rectangles=[...el.querySelectorAll('button')].map(n=>n.getBoundingClientRect())
      return Math.abs(b.width/b.height-1.5)<.01&&rectangles.every((r,i)=>r.x>=0&&r.y>=0&&
        r.right<=innerWidth+.1&&r.bottom<=innerHeight+.1&&rectangles.slice(i+1).every(t=>
          r.bottom<=t.y+.1||r.right<=t.x+.1||t.right<=r.x+.1||t.bottom<=r.y+.1))
    })
    check(clear,'按钮重叠或比例失真 '+width)
    const missed=await cloud.evaluate(root=>{
      const mask=atob(window.calls.filter(m=>m.action==='window.outline').at(-1).mask)
      const box=root.getBoundingClientRect()
      const inside=(px,py)=>{
        const x=Math.floor((px-box.x)*240/box.width),row=4*Math.floor((py-box.y)*240/box.height)
        return [row,row+2].some(i=>mask.charCodeAt(i)<=x&&x<mask.charCodeAt(i+1))
      }
      return [...document.querySelectorAll('.cloud-window button,.window-resize span')].filter(el=>{
        const b=el.getBoundingClientRect(),x=b.x+b.width/2,y=b.y+b.height/2
        if(el.dataset.edge){
          const ctx=document.createElement('canvas').getContext('2d')
          for(const part of root.querySelectorAll('.cloud-layers img,.cloud-layers canvas')){
            const r=part.getBoundingClientRect()
            ctx.drawImage(part,r.x-x,r.y-y,r.width,r.height)
          }
          if(!ctx.getImageData(0,0,1,1).data[3])return true
        }
        return !inside(x,y)||!el.contains(document.elementFromPoint(x,y))
      }).map(el=>el.dataset.edge||el.className)
    })
    check(!missed.length,'窗口点击范围漏掉了 '+missed.join(','))
  }
  await page.setViewportSize({width:342,height:228})
  await button('悬浮窗始终置顶').click()
  check((await prefs()).miniPinned===false,'置顶未保存')
  await button('换任务').click()
  await page.locator('.mini-tasks').waitFor()
  check(!await mask(),'列表仍被轮廓裁切')
  await page.keyboard.press('Escape')
  await cloud.waitFor()
  check(await button('换任务').evaluate(el=>el===document.activeElement),'任务返回焦点丢失')
  await button('查看提醒与设置').click()
  await page.locator('.mini-inbox').waitFor()
  await page.keyboard.press('Escape')
  await cloud.waitFor()
  check(await button('查看提醒与设置').evaluate(el=>el===document.activeElement),'提醒返回焦点丢失')
  await styles.press('Enter')
  await panel.waitFor()
  await page.keyboard.press('Escape')
  await cloud.waitFor()
  check(await styles.evaluate(el=>el===document.activeElement),'取消切换后键盘焦点丢失')
  rate=172.6;speed=1726
  await cloud.locator('.cloud-record').waitFor({timeout:3500})
  await cloud.locator('.cloud-record').waitFor({state:'detached',timeout:3000})
  confirmed=time+1
  await cloud.getByText('周额度已重置').waitFor({timeout:3500})
  await cloud.getByText('周余 96%').waitFor()
  await choose('放大镜','small',184,216)
  await page.locator('.lens .week-sun').waitFor({timeout:1600})
  check((await prefs()).miniPinned===false,'换风格重置了图钉')
  await choose('状态条','tech',280,116)
  await page.getByText('周额度已重置').waitFor({timeout:1600})
  check(contains(await mask(),.11,.46),'状态条左边被裁掉了')
  await choose('圆形仪表','dial',224,212)
  check(contains(await mask(),.42,.2),'圆形仪表顶端被裁掉了')
  check((await prefs()).miniPinned===false,'新的悬浮窗重置了图钉')
  await choose('仪表盘','standard',352,181)
  check(!await mask(),'仪表盘仍被上一款轮廓裁切')
  await page.locator('.mini-dial').waitFor()
  await choose('云朵','cloud',342,228)
  await cloud.waitFor()
  await cloud.hover()
  await button('关闭悬浮窗').click()
  check(await page.evaluate(()=>window.calls.at(-1).action==='window.close'),'关闭没有发送到托盘')
  await button('返回主窗口').click()
  await page.setViewportSize({width:1200,height:760})
  await button('打开悬浮窗').waitFor()
  check(!await mask(),'返回后仍有轮廓')
  await button('打开悬浮窗').click()
  await cloud.waitFor()
  // Mac and Linux use the system title bar and a string-valued message bridge.
  const url=page.url()
  let platform
  await page.route(url,async route=>{
    const response=await route.fetch()
    const body=(await response.text()).replace('data-frame="1"','data-platform="'+platform+'"')
    await route.fulfill({response,body})
  })
  await page.addInitScript(()=>{
    const channel={postMessage(value){
      const msg=JSON.parse(value)
      if(msg.action==='compact')
        window.dispatchEvent(new MessageEvent('codex-detective',{data:{id:msg.id,result:msg.enabled}}))
    }}
    window.codexDetective=channel
    window.webkit={messageHandlers:{codexDetective:channel}}
  })
  await page.emulateMedia({reducedMotion:'reduce',colorScheme:'dark'})
  for(platform of ['macos','linux']){
    await page.reload()
    for(const [miniSize,width,height] of [['standard',352,181],['small',184,216],['cloud',342,228],['tech',280,116],['dial',224,212]]){
      await page.setViewportSize({width:1160,height:760})
      await button('打开悬浮窗').waitFor({timeout:3000})
      await page.evaluate(miniSize=>window.dispatchEvent(new MessageEvent('codex-detective',{
        data:{miniSettings:{miniSize,miniTransparency:0,miniPinned:true}}
      })),miniSize)
      await button('打开悬浮窗').click()
      await page.setViewportSize({width,height})
      await page.mouse.move(-10,-10)
      const mini=page.locator('main.mini')
      await mini.locator('.mini-style').waitFor({timeout:2000})
      const buttons=mini.locator('.mini-style,.restore,.mini-close')
      check(await buttons.evaluateAll(list=>list.length===3&&list.every(b=>getComputedStyle(b).opacity==='0')),
        platform+' '+miniSize+' 隐藏时没有完整的三项控制')
      await mini.hover()
      for(const b of await buttons.all())await b.click({trial:true,timeout:1600})
      await button('关闭悬浮窗').click({timeout:1800})
      await mini.waitFor({state:'detached',timeout:1800})
    }
  }
  check(!errors.length,errors.join(' / '))
  return '五款互切、缩放、键盘、图钉、任务、提醒、破纪录、周重置、关闭与返回'
}
