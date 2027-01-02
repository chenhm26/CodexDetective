// A simulated desktop flag opts in to integrated controls. No real window receives commands.
async page=>{
  const button=name=>page.getByRole('button',{name,exact:true})
  const host=page.url()
  const name='检查订单离线重连后的保存流程 · Windows 端'
  const rows=[{name,project:'报表系统',key:'a'.repeat(16),rate:57.5,minute_tokens:3450,at:99,startedAt:80,finished:false,recent:[]}]
  let offline=false
  const meter={minutes:10080,used:36,at:100,plan:'pro'}
  let alerts=Array.from({length:20},(_,i)=>({model:'示例 '+i,effort:'高',length:'1–500'}))
  await page.route('**/sessions/*',route=>offline?route.fulfill({status:503,json:{}}):
    route.fulfill({json:{time:100,rows,meter,alerts,peaks:{speed:575,sessions:1}}}))
  await page.route('**/history?*',route=>route.fulfill({json:{ready:false,sessions:[],progress:[1,2]}}))
  const resize=page.locator('.window-resize')
  if(await button('关闭窗口').count()||await resize.count())throw Error('普通页面不应接管窗口')
  await page.route(host,async route=>{
    const response=await route.fetch()
    const body=(await response.text()).replace('data-desktop="1"','data-desktop="1" data-frame="1"')
    await route.fulfill({response,body})
  })
  await page.addInitScript(()=>{
    const host=new EventTarget()
    const reply=data=>host.dispatchEvent(new MessageEvent('message',{data}))
    window.visibility=windowHidden=>reply({windowHidden})
    let maximized=false
    window.commands=[]
    host.postMessage=m=>{
      if(m.action==='compact')reply({id:m.id,result:m.enabled})
      if(m.action.startsWith('window.')){
        window.commands.push(m)
        if(m.action==='window.toggle')reply({windowMaximized:maximized=!maximized})
      }
    }
    window.chrome??={}
    window.chrome.webview=host
  })
  async function fits(width,height,bar){
    await page.setViewportSize({width,height})
    await button(bar==='header'?'关闭窗口':'关闭悬浮窗').waitFor()
    // ResizeObserver switches the mini layout on the next frame.
    if(bar==='.mini-bar')await page.locator(width<288||height<148?'.mini[data-small]':'.mini:not([data-small])').waitFor()
    if(bar==='.mini-bar')await page.locator('.mini').hover()
    const issue=await page.locator(bar).evaluate(el=>{
      const actions=el.querySelectorAll('button')
      if(getComputedStyle(el).webkitAppRegion!=='drag')return '没有拖动区'
      if(el.scrollWidth>el.clientWidth+1||el.getBoundingClientRect().right>innerWidth+1)return '顶栏溢出'
      const badge=el.querySelector('.alert-button b')
      if(badge&&badge.getBoundingClientRect().right>el.querySelector('.capture-entry').getBoundingClientRect().left)
        return '提醒角标遮挡采集入口'
      for(const b of actions){
        const r=b.getBoundingClientRect()
        if(!r.width)continue
        if(getComputedStyle(b).webkitAppRegion!=='no-drag'||!b.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)))
          return b.getAttribute('aria-label')||'控件无法点击'
      }
    })
    if(issue)throw Error(issue+' '+width)
  }
  async function checkResize(){
    const {width,height}=page.viewportSize()
    const directions=['nw','n','ne','w','e','sw','s','se']
    const before=await page.evaluate(()=>window.commands.length)
    const x=width/2,y=height/2
    for(const [left,top] of [[1,1],[x,1],[width-1,1],[1,y],[width-1,y],
      [1,height-1],[x,height-1],[width-1,height-1]]){
      await page.mouse.click(left,top)
    }
    const actions=await page.evaluate(start=>window.commands.splice(start),before)
    if(actions.map(m=>m.edge).join()!==directions.join()||
      actions.some(m=>m.action!=='window.resize'||Object.keys(m).length!==3))
      throw Error('八个透明缩放区的方向或消息不匹配')
    const issue=await resize.evaluate(el=>{
      const surface=document.querySelector('main')
      const rect=surface.getBoundingClientRect()
      if(rect.left!==0||rect.top!==0||rect.right!==innerWidth||rect.bottom!==innerHeight)return '窗口内容未铺满'
      if(el.contains(document.elementFromPoint(6,6)))return '缩放区盖住内容'
      if([...el.children].some(n=>{
        const style=getComputedStyle(n)
        return style.backgroundColor!=='rgba(0, 0, 0, 0)'||style.webkitAppRegion!=='no-drag'
      }))return '边缘有底色或误触拖动'
    })
    if(issue)throw Error(issue)
  }
  async function checkHeader(){
    const actions=page.locator('header button:visible')
    const layout=()=>actions.evaluateAll(buttons=>buttons.map(b=>{
      const {x,y,width,height}=b.getBoundingClientRect()
      return [b.getAttribute('aria-label'),x,y,width,height]
    }))
    const expected=await layout()
    if(expected.length!==9)throw Error('桌面主窗应有九个按钮 '+JSON.stringify(expected))
    for(const name of ['请求明细','异常记录','统计分析','订阅额度','常见问题','实时监控']){
      await button(name).click()
      const actual=await layout()
      if(JSON.stringify(actual)!==JSON.stringify(expected))throw Error(name+' 顶栏变化 '+JSON.stringify(actual))
    }
    const consistent=await actions.evaluateAll(buttons=>buttons.every(b=>{
      const style=getComputedStyle(b)
      return b.offsetWidth===b.offsetHeight&&b.offsetWidth===buttons[0].offsetWidth&&
        style.borderRadius==='50%'&&style.backgroundColor===getComputedStyle(buttons[0]).backgroundColor
    }))
    if(!consistent)throw Error('顶栏按钮的尺寸、圆角或背景不一致')
  }
  try{
    await page.reload()
    await button('打开悬浮窗').waitFor()
    await button('核对模型名（可选）').waitFor()
    await button('20 条提醒').waitFor()
    await page.emulateMedia({reducedMotion:'no-preference'})
    await button('暂停角色动画').waitFor()
    await page.evaluate(()=>window.visibility(true))
    await page.locator('main[data-still]').waitFor({timeout:2000})
    await page.evaluate(()=>window.visibility(false))
    await page.locator('main:not([data-still])').waitFor()
    await button('暂停角色动画').click()
    await page.evaluate(()=>{window.visibility(true);window.visibility(false)})
    await button('播放角色动画').waitFor()
    await page.emulateMedia({reducedMotion:'reduce'})
    await checkHeader()
    for(const width of [320,390,520,620,772,810,900,1024,1151,1366,1920]){
      await fits(width,710,'header')
      if(width===320||width===772)await checkHeader()
    }
    await checkResize()
    await button('最大化窗口').click()
    await button('还原窗口').waitFor()
    if(await resize.count())throw Error('最大化时不应保留缩放区')
    await button('还原窗口').click()
    alerts=[]
    await button('提醒与偏好').waitFor()
    await button('跟随选中').click()
    await button('请求明细').click()
    await button('全屏').click()
    await button('退出全屏').waitFor()
    if(!await button('打开悬浮窗').isVisible()||!await button('打开悬浮窗').isDisabled())
      throw Error('全屏时应保留悬浮窗入口并暂时禁用')
    await button('退出全屏').click()
    await button('全屏').waitFor()
    await button('打开悬浮窗').click()
    for(const width of [352,310,292])await fits(width,151,'.mini-bar')
    await checkResize()
    await page.getByText('报表系统',{exact:true}).waitFor()
    const end=page.locator('.mini .task-name span').last()
    if(await end.innerText()!=='Windows 端'||await end.evaluate(e=>e.clientWidth<e.scrollWidth))
      throw Error('窗口按钮挤掉了任务名末尾')
    for(const colorScheme of ['light','dark']){
      await page.emulateMedia({colorScheme})
      for(const [width,height] of [[240,108],[224,104],[284,140],[352,108],[240,181]]){
        await fits(width,height,'.mini-bar')
        if(await page.locator('.mini-bar button:visible').count()!==4)
          throw Error('窄仪表盘顶栏应保留会话选择、风格、返回主窗口和关闭')
        const issue=await page.locator('.mini').evaluate(el=>{
          if(el.scrollWidth>innerWidth||el.scrollHeight>innerHeight)return '悬浮窗溢出'
          const rect=s=>el.querySelector(s).getBoundingClientRect()
          const bar=rect('.mini-bar'),foot=rect('.mini-bottom')
          for(const selector of ['.mini-reading','.mini-dial']){
            const box=rect(selector)
            if(box.top<bar.bottom-1||box.bottom>foot.top+1||box.height<32)return selector+' 与顶栏或底栏重叠'
          }
          if(rect('.mini-number small').right>rect('.mini-dial').left)return '读数盖住小叽'
          const status=el.querySelector('.mini-bottom .mini-scope')
          if(!status?.innerText||!el.querySelector('.mini-bottom').innerText.includes('64%'))return '底栏缺少状态或余量'
          if(status.scrollWidth>status.clientWidth+1)return '任务状态被截断'
          const title=el.querySelector('.mini-switch')
          if(!title.innerText.includes('Windows 端')||!title.title.includes('报表系统'))return '跟随任务不明确'
          const suffix=title.querySelector('.task-name span:last-child')
          if(!suffix.clientWidth||suffix.clientWidth<suffix.scrollWidth)return '任务名末尾被截断'
          if(!rect('.mini-switch svg').width)return '没有显示换任务入口'
          const pin=el.querySelector('.mini-pin')
          if(!pin||getComputedStyle(pin).webkitAppRegion!=='no-drag')return '图钉被拖动区覆盖'
          const point=pin.getBoundingClientRect()
          if(point.right>innerWidth||!pin.contains(document.elementFromPoint(point.x+point.width/2,point.y+point.height/2)))
            return '图钉无法点击'
          if(getComputedStyle(el).opacity!=='1')return '原生窗口内重复叠加了透明度'
        })
        if(issue)throw Error(width+'×'+height+' '+issue)
      }
    }
    await fits(224,104,'.mini-bar')
    await checkResize()
    await button('换任务').click()
    await button('全部会话').click()
    await page.locator('.mini-switch',{hasText:'全部会话'}).waitFor()
    for(const [width,height] of [[284,140],[240,108],[224,104]]){
      await fits(width,height,'.mini-bar')
      const clipped=await page.locator('.mini-bottom').evaluate(el=>{
        if(el.scrollWidth>el.clientWidth+1||el.scrollHeight>el.clientHeight+2)return true
        return [...el.querySelectorAll('button')].some(b=>{
          const r=b.getBoundingClientRect()
          return [.2,.5,.8].some(y=>!b.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height*y)))
        })
      })
      if(clipped)throw Error('紧凑悬浮窗的合计状态或按钮被裁切 '+width)
      if(!await page.getByText('1 个可测',{exact:true}).isVisible())throw Error('没有显示合计状态')
      if(await page.getByText('提醒中心',{exact:true}).isVisible())throw Error('迷你窗空提醒应只显示铃铛')
    }
    const warning=page.getByText('已断开，等待重连',{exact:true})
    offline=true
    await warning.waitFor()
    if(await warning.evaluate(el=>el.scrollWidth>el.clientWidth))throw Error('断线提示被截断')
    offline=false
    await warning.waitFor({state:'hidden'})
    await button('换任务').click()
    await page.locator('.mini-task').first().click()
    await page.locator('.mini-switch',{hasText:'Windows 端'}).waitFor()
    await button('换任务').click()
    await fits(224,104,'.mini-bar')
    await page.keyboard.press('Escape')
    if(!await button('换任务').evaluate(el=>document.activeElement===el))throw Error('返回紧凑悬浮窗时失焦')
    await page.locator('.mini-bell').click()
    await fits(224,104,'.mini-bar')
    await page.keyboard.press('Escape')
    await fits(292,151,'.mini-bar')
    await page.locator('.mini-scope-toggle').waitFor()
    if(await button('最小化窗口').count()||await button('最大化窗口').count())throw Error('仪表盘仍有缩放按钮')
    await button('关闭悬浮窗').click()
    await button('换任务').click()
    await fits(292,151,'.mini-bar')
    await page.keyboard.press('Escape')
    await page.locator('.mini-bell').click()
    await fits(292,151,'.mini-bar')
    await page.keyboard.press('Escape')
    await button('返回主窗口').click()
    await fits(900,640,'header')
    await page.getByRole('heading',{name:'请求明细',exact:true}).waitFor()
    await button('关闭窗口').click()
    const cmds=await page.evaluate(()=>window.commands)
    if(cmds.map(m=>m.action).join()!=='window.toggle,window.toggle,window.close,window.close'||
      cmds.some(m=>Object.keys(m).length!==2))throw Error('窗口指令不匹配')
    return '原生回退、主窗六页九个按钮、十一档宽度、明细页往返悬浮窗、拖动区和窗口指令'
  }finally{
    await page.unroute(host)
    await page.unroute('**/sessions/*')
    await page.unroute('**/history?*')
  }
}
