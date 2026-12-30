// Hover from the page into the real offline widget so the pointer can also leave it.
async page=>{
  const base=page.url()
  const errors=[]
  page.on('pageerror',e=>errors.push(e.message))
  const check=(ok,reason)=>{if(!ok)throw Error(reason)}
  await page.setViewportSize({width:1140,height:760})
  await page.emulateMedia({reducedMotion:'no-preference',colorScheme:'light'})
  const leave=()=>page.mouse.move(8,8)
  const move=async root=>{
    const rect=await root.boundingBox()
    await page.mouse.move(rect.x+rect.width*.54,rect.y+rect.height*.53)
  }
  const inspect=async(root,type)=>{
    const instrument=['tech','dial'].includes(type)
    const buttons=root.locator(instrument?'.instrument-tools button':'.restore,.mini-style,.mini-close')
    const count=instrument?5:3
    const state=()=>buttons.evaluateAll(nodes=>nodes.map(b=>{
      const css=getComputedStyle(b),r=b.getBoundingClientRect()
      return {opacity:Number(css.opacity),events:css.pointerEvents,rect:[r.x,r.y,r.width,r.height],
        covered:!b.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2))}
    }))
    const idle=async()=>{
      const s=await state()
      check(s.length===count&&s.every(b=>!b.opacity&&b.events==='none'&&b.covered),type+' 隐藏按钮仍可见或可点击 '+JSON.stringify(s))
      return s.map(b=>b.rect)
    }
    const visible=async()=>{
      const s=await state()
      check(s.length===count&&s.every(b=>b.opacity===1&&b.events!=='none'&&!b.covered),type+' 按钮未完全显示 '+JSON.stringify(s))
    }
    const meter=root.locator('.mini-number,.lens-value,.cloud-digits,.instrument-speed').first()
    await meter.waitFor({timeout:5000})
    await leave()
    await page.waitForTimeout(400)
    const before=await idle()
    const box=await meter.boundingBox()
    if(!instrument)for(const selector of ['.mini-pin,.cloud-pin','.mini-bell,.lens-bell,.cloud-bell']){
      check(await root.locator(selector).first().evaluate(b=>getComputedStyle(b).opacity==='1'),type+' 错藏了提醒或图钉')
    }
    // Observe frames in the page so a busy runner can't miss the entire fade between two calls.
    const [mid]=await Promise.all([buttons.evaluateAll(nodes=>new Promise(resolve=>{
      const end=performance.now()+1500
      function sample(){
        if(nodes.some(b=>{
          const opacity=Number(getComputedStyle(b).opacity)
          return opacity>0&&opacity<1
        }))return resolve(nodes.map(b=>{
          const {x,y,width,height}=b.getBoundingClientRect()
          return [x,y,width,height]
        }))
        if(performance.now()>=end)return resolve(null)
        requestAnimationFrame(sample)
      }
      sample()
    })),move(root)])
    check(mid,type+' 缺少渐显过渡')
    check(JSON.stringify(mid)===JSON.stringify(before),type+' 动画移动了点击位置')
    await page.waitForTimeout(230)
    await visible()
    check(JSON.stringify(await meter.boundingBox())===JSON.stringify(box),type+' 数字位移')
    for(const b of await buttons.all())await b.click({trial:true,timeout:1500})
    await leave()
    await page.waitForTimeout(60)
    await move(root)
    await page.waitForTimeout(250)
    await visible()
    await leave()
    await page.waitForTimeout(instrument?440:300)
    await idle()
    await page.emulateMedia({reducedMotion:'reduce'})
    await move(root)
    await page.waitForTimeout(40)
    await visible()
    check(await buttons.evaluateAll(list=>list.every(b=>!b.getAnimations({subtree:true}).length)),type+' 减少动态效果仍在播放')
    await leave()
    await page.waitForTimeout(60)
    await idle()
    // The standalone lab also has speed, background and playback controls.
    for(let i=0;i<24&&!await root.locator('.mini-style:focus-visible').count();i++)
      await page.keyboard.press('Tab')
    check(await root.locator('.mini-style:focus-visible').count(),type+' 无法用 Tab 选中风格')
    await visible()
    if(instrument){
      for(const selector of ['.instrument-bell','.mini-pin','.mini-close']){
        await page.keyboard.press('Tab')
        check(await root.locator(selector+':focus-visible').count(),type+' 控制顺序错误 '+selector)
        await visible()
      }
      for(let i=0;i<3;i++)await page.keyboard.press('Shift+Tab')
    }
    await page.keyboard.press('Enter')
    await page.getByRole('button',{name:'云朵',exact:true}).waitFor({timeout:2000})
    await page.keyboard.press('Escape')
    await page.emulateMedia({reducedMotion:'no-preference'})
  }
  for(const style of ['standard','small','cloud','tech','dial']){
    await page.goto(base+'demo')
    await page.evaluate(miniSize=>localStorage.setItem('detective.settings.v1',JSON.stringify({pins:[],disabled:[],miniSize})),style)
    await page.reload()
    await page.getByRole('button',{name:'预览悬浮窗'}).click()
    await inspect(page.locator('.mini-preview[data-size="'+style+'"] .mini'),style)
  }
  await page.goto(base+'cloud')
  await inspect(page.locator('.cloud-window'),'独立预览')
  const touch=await page.context().browser().newContext({hasTouch:true,viewport:{width:390,height:844}})
  try{
    const phone=await touch.newPage()
    await phone.goto(base+'cloud')
    await phone.locator('.cloud-window[data-ready=true]').waitFor()
    const group=phone.locator('.cloud-tools button')
    check(await group.evaluateAll(list=>list.length===3&&list.every(b=>getComputedStyle(b).opacity==='1')),'触屏无法发现按钮')
    await phone.locator('.mini-style').tap({timeout:2000})
    await phone.getByRole('button',{name:'仪表盘',exact:true}).waitFor({timeout:2000})
    for(const [style,label] of [['tech','状态条'],['dial','圆形仪表']]){
      await phone.getByRole('button',{name:label,exact:true}).tap()
      const widget=phone.locator('.mini-preview[data-size='+style+']')
      await widget.locator('.instrument-speed').waitFor()
      check(await widget.evaluate(el=>el.scrollWidth<=el.clientWidth&&el.scrollHeight<=el.clientHeight),label+'触屏溢出')
      for(const b of await widget.locator('.instrument-tools button').all())await b.tap({trial:true,timeout:1600})
      await widget.getByRole('button',{name:'换任务'}).tap()
      await widget.getByRole('button',{name:'返回速度'}).tap()
      await widget.getByRole('button',{name:'切换风格'}).tap()
    }
    await phone.getByRole('button',{name:'云朵',exact:true}).tap()
    await phone.locator('.mini-preview[data-size=cloud]').waitFor()
  }finally{await touch.close()}
  check(!errors.length,errors.join(' / '))
  return '五款悬浮窗和独立预览的隐藏、淡入、移出、快速返回、键盘、触屏及减少动态效果'
}
