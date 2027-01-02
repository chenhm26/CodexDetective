// Simulated desktop only, including the score in tenths used by PeakRecords.
async page=>{
  const button=name=>page.getByRole('button',{name,exact:true})
  const host=page.url()
  await page.route(host,async r=>{
    const response=await r.fetch()
    const body=(await response.text()).replace('data-desktop="1"','data-desktop="1" data-frame="1"')
    await r.fulfill({response,body})
  })
  await page.addInitScript(()=>{
    const bridge=new EventTarget()
    window.actions=[]
    window.reply=data=>bridge.dispatchEvent(new MessageEvent('message',{data}))
    bridge.postMessage=m=>{
      window.actions.push(m)
      if(m.action==='compact')window.reply({id:m.id,result:m.enabled})
      if(m.action==='window.outline'&&m.mask&&!window.holdOutline)window.reply({miniOutline:m.id})
    }
    window.chrome??={}
    window.chrome.webview=bridge
  })
  let rate=97.4,speed=1000,failed=false,time=500
  await page.route('**/sessions/*',r=>failed?r.fulfill({status:503,json:{}}):r.fulfill({json:{
    time:++time,peaks:{speed,sessions:1},meter:{minutes:10080,used:36,at:time},
    rows:[{key:'a'.repeat(16),name:'测试放大镜',at:time,startedAt:500,rate,minute_tokens:Math.round(rate*60),recent:[]}]
  }}))
  await page.reload()
  await button('测试放大镜').waitFor()
  // Hold the last layer so the first visible frame is checked on a cold start.
  let releaseFace
  const delayed=new Promise(resolve=>{ releaseFace=resolve })
  await page.route('**/lens-expressions.webp',async route=>{
    await delayed
    await route.continue()
  })
  await page.evaluate(()=>window.reply({miniSettings:{miniSize:'small',miniTransparency:0,miniPinned:true}}))
  await button('打开悬浮窗').click()
  await page.setViewportSize({width:184,height:216})
  const lens=page.locator('.lens'),record=page.locator('.lens-record')
  const reading=n=>lens.locator('.spoken-speed',{hasText:n.toFixed(1)}).waitFor({state:'attached'})
  await reading(rate)
  const partial=await lens.locator('.lens-value').isVisible()
  await page.mouse.move(-10,-10)
  releaseFace()
  if(partial)throw Error('图层未到齐时显示了不完整的放大镜')
  await lens.getByText('周余 64%').waitFor()
  await lens.locator('img').evaluateAll(nodes=>Promise.all(nodes.map(n=>n.decode())))
  const key=()=>page.locator('main.mini').evaluate(el=>getComputedStyle(el).backgroundColor)
  if(await key()!=='rgba(0, 0, 0, 0)')throw Error('透明底色未覆盖整个悬浮窗')
  const transparent=()=>lens.evaluate(el=>{
    for(let layer=el;layer;layer=layer.parentElement){
      const style=getComputedStyle(layer)
      if(style.backgroundColor!=='rgba(0, 0, 0, 0)'||style.backgroundImage!=='none')return false
    }
    return !el.querySelector('.lens-sky')
  })
  if(!await transparent())throw Error('放大镜或小叽背后仍有底板')
  const outlines=()=>page.evaluate(()=>window.actions.filter(m=>m.action==='window.outline').map(m=>m.mask))
  if((await outlines())[0]?.length!==1280)throw Error('缺少窗口轮廓')
  await page.evaluate(()=>window.reply({windowMaximized:true}))
  await lens.waitFor()
  await page.evaluate(()=>window.reply({windowMaximized:false}))
  if(await record.count())throw Error('首次加载不应庆祝')
  if(await lens.locator('.lens-actor,.lens-pulse').count())throw Error('减少动态效果时不应跳出镜框')
  const missedTargets=()=>page.evaluate(()=>{
    const box=document.querySelector('.lens').getBoundingClientRect()
    return [...document.querySelectorAll('.window-resize span')].filter(el=>{
      const b=el.getBoundingClientRect(),x=b.left+b.width/2,y=b.top+b.height/2
      if(document.elementFromPoint(x,y)!==el) return true
      // Probe the artwork itself at each native resize target.
      const ctx=document.createElement('canvas').getContext('2d')
      for(const image of document.querySelectorAll('.lens-artwork img')){
        if(image.closest('[hidden]')) continue
        const r=image.getBoundingClientRect(),clip=image.parentElement.getBoundingClientRect()
        if(x>=clip.left&&x<clip.right&&y>=clip.top&&y<clip.bottom)
          ctx.drawImage(image,r.left-x,r.top-y,r.width,r.height)
      }
      return !box.width||ctx.getImageData(0,0,1,1).data[3]<128
    }).map(el=>el.dataset.edge)
  })
  const missed=await missedTargets()
  if(missed.length)throw Error('缩放手柄在镜框外 '+missed)
  await lens.screenshot({path:'lens-rest.png'})
  // Simulate a busy Windows host. The previous (idle) region still clips all three circles.
  await page.evaluate(()=>{window.holdOutline=true})
  await lens.hover()
  await page.waitForFunction(()=>window.actions.filter(m=>m.action==='window.outline').length>=2)
  const tools=lens.locator('.lens-tools button')
  await page.evaluate(()=>window.reply({miniOutline:window.actions.find(m=>m.action==='window.outline').id}))
  if(!await tools.evaluateAll(nodes=>nodes.length===3&&nodes.every(b=>
    getComputedStyle(b).opacity==='0'&&getComputedStyle(b).pointerEvents==='none')))
    throw Error('窗口还在使用镜框轮廓，按钮已提前显示')
  await page.evaluate(()=>{
    window.holdOutline=false
    window.reply({miniOutline:window.actions.filter(m=>m.action==='window.outline').at(-1).id})
  })
  await page.locator('main[data-mini-tools=shown]').waitFor()
  const hoverMasks=await outlines()
  if(hoverMasks.length!==2||hoverMasks[0]===hoverMasks[1]||hoverMasks[1].length!==1280)
    throw Error('放大镜没有为浮现的按钮展开轮廓')
  const clippedTools=await lens.evaluate(el=>{
    const box=el.getBoundingClientRect()
    const rows=atob(window.actions.filter(m=>m.action==='window.outline').at(-1).mask)
    return [...el.querySelectorAll('.lens-tools button')].filter(button=>{
      const r=button.getBoundingClientRect()
      for(let i=0;i<32;i++){
        const angle=2*Math.PI*i/32
        const x=r.x+r.width*(.5+.46*Math.cos(angle)),y=r.y+r.height*(.5+.46*Math.sin(angle))
        if(!button.contains(document.elementFromPoint(x,y)))return true
        const col=(x-box.x)*240/box.width,row=4*Math.floor((y-box.y)*240/box.height)
        if(![row,row+2].some(k=>rows.charCodeAt(k)<=col&&col<rows.charCodeAt(k+1)))return true
      }
      return false
    }).map(b=>b.getAttribute('aria-label'))
  })
  if(clippedTools.length)throw Error('按钮外沿被窗口裁切或遮挡 '+clippedTools)
  for(const [i,v] of [0,20,97.4,180,320].entries()){
    rate=v
    if(v>100)speed=v*10
    await lens.locator('[data-tier="'+i+'"]').waitFor()
    if(await lens.locator('.lens-actor,.lens-pulse,.lens-burst').count())throw Error('静态档位仍在播放动作')
    if(i>=3){
      await record.waitFor()
      if(!await record.evaluate((el,n)=>el.textContent.includes('新纪录')&&el.getAttribute('aria-label').includes(n),String(v)))
        throw Error('没有显示对应的新纪录 '+v)
    }
  }
  await record.waitFor({state:'hidden'})
  if(await lens.evaluate(el=>el.getAnimations({subtree:true}).some(a=>a.effect.getTiming().iterations===Infinity)))
    throw Error('减少动态效果时仍在循环')
  failed=true
  await lens.getByText('等待重连').waitFor()
  failed=false
  rate=350; speed=3500
  await reading(rate)
  if(await record.count())throw Error('重连时误报')
  await page.emulateMedia({reducedMotion:'no-preference'})
  rate=360; speed=3600
  await lens.locator('.lens-crown').waitFor()
  const poses=await lens.evaluate(async el=>{
    const seen=new Set()
    const box=el.querySelector('.lens-readout').getBoundingClientRect()
    const end=performance.now()+2200
    const initial=[...el.querySelectorAll('img')]
    while(performance.now()<end&&el.querySelector('.lens-actor')){
      if(initial.some(img=>!img.isConnected||!img.naturalWidth))throw Error('切换动作时重新加载了图层')
      const b=el.querySelector('.lens-readout').getBoundingClientRect()
      if(b.x!==box.x||b.y!==box.y||b.width!==box.width)throw Error('动作使读数区移位')
      seen.add(el.querySelector('.lens-actor').dataset.pose)
      await new Promise(resolve=>setTimeout(resolve,40))
    }
    if(initial.some(img=>!img.isConnected))throw Error('落地时卸载了图层')
    return [...seen]
  })
  if(poses.length<3)throw Error('破纪录未播放多帧动作 '+poses)
  const clipped=await missedTargets()
  if(clipped.length)throw Error('角色动作期间无法缩放 '+clipped)
  await lens.locator('.lens-mascot').waitFor()
  await record.waitFor({state:'hidden'})
  rate=365; speed=3650
  await lens.locator('.lens-crown').waitFor()
  await page.emulateMedia({reducedMotion:'reduce'})
  await lens.locator('.lens-actor').waitFor({state:'hidden'})
  await lens.locator('.lens-record').waitFor()
  await button('悬浮窗始终置顶').click()
  if(await button('悬浮窗始终置顶').getAttribute('aria-pressed')!=='false')throw Error('手柄不能取消置顶')
  await button('查看提醒与设置').click()
  await page.getByText('暂无待查看的提醒').waitFor()
  if(await key()==='rgba(0, 0, 0, 0)')throw Error('提醒面板仍为透明底色')
  const masks=await outlines()
  if(masks.length!==3||masks[2]!=='')throw Error('动画重设轮廓，或提醒面板被裁剪')
  await page.keyboard.press('Escape')
  await lens.locator('.lens-frame').waitFor()
  if(!await transparent())throw Error('从提醒返回后没有恢复透明背景')
  await button('换任务').click()
  await page.locator('.mini-task').first().click()
  await lens.getByText('测试放大镜').waitFor()
  if(await record.count())throw Error('切换任务时误报')
  rate=367; speed=3670
  await lens.getByText('本次新高').waitFor()
  await lens.hover()
  // A delayed frame must not let the native region shrink before the fade finishes.
  await page.emulateMedia({reducedMotion:'no-preference'})
  const slow=await page.addStyleTag({content:'[data-mini-tools=idle] .lens-tools button { transition-delay:500ms!important }'})
  const expanded=(await outlines()).at(-1)
  await page.mouse.move(-10,-10)
  await page.locator('main[data-mini-tools=idle]').waitFor()
  await page.waitForTimeout(250)
  if(!await tools.evaluateAll(nodes=>nodes.every(b=>Number(getComputedStyle(b).opacity)>0))||
    (await outlines()).at(-1)!==expanded)throw Error('放大镜按钮尚未淡出就被裁切')
  await page.waitForFunction(mask=>window.actions.filter(m=>m.action==='window.outline').at(-1).mask!==mask,expanded)
  if(!await tools.evaluateAll(nodes=>nodes.every(b=>getComputedStyle(b).opacity==='0')))
    throw Error('按钮仍可见时提前缩回了镜框轮廓')
  await slow.evaluate(el=>el.remove())
  await page.emulateMedia({reducedMotion:'reduce'})
  await lens.hover()
  if(await button('换任务').evaluate(el=>getComputedStyle(el).backgroundColor!=='rgba(0, 0, 0, 0)'))
    throw Error('鼠标移到读数上时出现遮挡数字的浅色方块')
  if(await button('最小化窗口').count()||await button('最大化窗口').count())throw Error('放大镜仍有缩放按钮')
  for(const action of ['返回主窗口','关闭悬浮窗']){
    const b=button(action)
    await b.click({trial:true})
    if(!await b.evaluate(el=>{
      const r=el.getBoundingClientRect(),s=getComputedStyle(el)
      return r.left>document.querySelector('.lens-readout').getBoundingClientRect().right&&
        Math.abs(r.width-r.height)<.1&&s.borderRadius==='50%'
    }))throw Error(action+' 未放在镜框外沿')
  }
  if(!await lens.locator('.lens-unit').evaluate(el=>getComputedStyle(el).opacity==='1'))
    throw Error('悬停时 tok/s 被遮挡')
  await button('关闭悬浮窗').click()
  if(!await page.evaluate(()=>window.actions.at(-1).action==='window.close'))throw Error('悬浮窗关闭指令错误')
  await button('返回主窗口').click()
  await page.setViewportSize({width:1000,height:740})
  await button('打开悬浮窗').waitFor()
  if(await page.evaluate(()=>getComputedStyle(document.body).backgroundColor==='rgba(0, 0, 0, 0)'))
    throw Error('返回主窗口后仍为透明背景')
  return '放大镜、五档、连续纪录、重连、图钉、提醒、跟随、窗口控制及还原'
}
